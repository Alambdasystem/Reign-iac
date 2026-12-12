"""Private REIGN Core gateway for Temporal workflows and Computer sessions."""
import os
import asyncio
import secrets
import uuid
from typing import Literal
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from temporalio.client import Client
from temporalio.exceptions import ApplicationError
from temporalio.api.workflowservice.v1 import GetSystemInfoRequest

from reign.mail_connections import MailConnections
from reign.mail_routes import install as install_mail_routes
from reign.config import QUEUE, NAMESPACE, checked_url, computer_url, temporal_address
from reign.session_errors import BrowserOccupied, browser_occupied_response
from reign.owned_workflow import execute_owned_workflow
from reign.tool_errors import ACTION_MESSAGES, BrowserActionError, browser_action_error_response
from reign.voice import VoiceBroker, VoiceError, capabilities as voice_capabilities, read_offer, voice_error_response
from reign.speech import PrivateSpeech, read_speech_request
from reign.voiceover import VoiceoverError, VoiceoverRequest, capabilities as voiceover_capabilities, render as render_voiceover, voiceover_error_response


def authorize(request: Request):
    expected = os.environ.get("CORE_TOKEN", "")
    supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
    if len(expected) < 32 or not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(timeout=60.0, trust_env=False)
    from reign.agent import AgentRuntime
    from reign.mcp_client import MCPTools, WorkspaceMCP
    # Opt-in only. A missing disk, invalid key or failed archive initialization
    # aborts startup rather than switching silently to process-local history.
    archive = None
    if os.environ.get("REIGN_HISTORY_MODE", "disabled") == "disk":
        from reign.disk_history import HistoryArchive
        archive = HistoryArchive.from_env()
    genesis = None
    if os.environ.get("GENESIS_DRAFT_MODE", "disabled") == "enabled":
        from reign.genesis_pilot import GenesisPilot
        genesis = GenesisPilot.from_env()
    nodes = None
    if os.environ.get("REIGN_NODES_MODE", "disabled") == "inventory":
        from reign.distributed_nodes import NodeRegistry
        nodes = NodeRegistry.from_env()
    team = None
    team_media = None
    team_browser = None
    team_voice = None
    if os.environ.get("REIGN_TEAM_MODE", "disabled") == "disk":
        from reign.team_api import TeamRuntime
        from reign.team_store import TeamStore
        from reign.team_media import TeamMedia
        from reign.team_assistant import TeamAssistant
        from reign.team_browser import TeamBrowser
        from reign.voice import configuration
        team = TeamRuntime(TeamStore.from_env())
        await team.start()
        team_media = TeamMedia()
        team_browser = TeamBrowser(team)
        team.attachment_validator = team_media.validate_attachments
        team.transcription_validator = team_media.validate_transcription
        try:
            configuration()
        except VoiceError:
            pass
        else:
            team.assistant = TeamAssistant(app.state.http, team_media, browser=team_browser)
            team.features.update(speech=True, vision=True, transcription=True, camera_to_ai=True,
                                 screen_to_ai=True, voice_output=True, live_voice=True)
    # Optional diagnostic uses the already-running private Tailscale socket.
    # It never changes the active LangGraph, team, speech or voice providers.
    from reign.ollama_tailnet_probe import schedule_startup_probe
    ollama_probe_task = schedule_startup_probe()
    app.state.mail = MailConnections(team.store if team is not None else None, app.state.http)
    mail_mcp = WorkspaceMCP()
    mail_mcp.mail_key = secrets.token_urlsafe(32)
    app.state.mail_mcp = mail_mcp
    try:
        async with mail_mcp.connect() as connection:
            app.state.agent = AgentRuntime(adapter=MCPTools(connection), archive=archive)
            app.state.genesis = genesis
            app.state.nodes = nodes
            app.state.voice = VoiceBroker(app.state.http)
            if team is not None and team.assistant is not None:
                team.assistant.skills_mcp = connection
                from reign.team_voice import TeamVoice
                team_voice = TeamVoice(team, app.state.voice)
                await team_voice.start()
            app.state.private_speech = PrivateSpeech(app.state.http)
            app.state.voiceover_slots = asyncio.Semaphore(2)
            app.state.team = team
            app.state.team_media = team_media
            app.state.team_browser = team_browser
            app.state.team_voice = team_voice
            if team_browser is not None:
                await team_browser.start()
            try:
                yield
            finally:
                if team_voice is not None:
                    await team_voice.shutdown()
                if team is not None:
                    await team.shutdown()
                if team_browser is not None:
                    await team_browser.shutdown()
                if team_media is not None:
                    await team_media.aclose()
                await app.state.agent.shutdown()
    finally:
        if ollama_probe_task is not None:
            ollama_probe_task.cancel()
            await asyncio.gather(ollama_probe_task, return_exceptions=True)
        await app.state.http.aclose()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_exception_handler(VoiceError, voice_error_response)
app.add_exception_handler(VoiceoverError, voiceover_error_response)
app.add_exception_handler(BrowserOccupied, browser_occupied_response)
app.add_exception_handler(BrowserActionError, browser_action_error_response)
from reign.team_api import install as install_team_routes
install_team_routes(app, authorize)
from reign.team_media import install as install_team_media_routes
install_team_media_routes(app)
from reign.team_browser import install as install_team_browser_routes
install_team_browser_routes(app)
from reign.team_voice import install as install_team_voice_routes
install_team_voice_routes(app)


class OpenRequest(BaseModel):
    url: str = "https://alambda-forge.onrender.com/"


def workflow_http_error(error, uncertain=False):
    """Preserve expected worker rejections across Temporal's exception wrappers."""
    cause = error
    for _ in range(5):
        if isinstance(cause, ApplicationError):
            if cause.type == "ControlChanged":
                return HTTPException(409, "Control changed; refresh the session")
            if cause.type == "WorkerOccupied":
                return BrowserOccupied()
            if cause.type in {"BrowserActionRejected", "BrowserActionUncertain"}:
                code = getattr(cause, "message", "")
                return BrowserActionError(code if code in ACTION_MESSAGES else "action_uncertain")
        cause = getattr(cause, "cause", None)
        if cause is None:
            break
    return BrowserActionError("action_uncertain") if uncertain else HTTPException(503, "Computer workflow failed")


class NavigateRequest(BaseModel):
    url: str
    epoch: int = Field(ge=0)


class BrowserEffectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    epoch: int = Field(ge=0)
    observation_id: str = Field(min_length=16, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    action: Literal["click", "fill", "press", "scroll"]
    ref: str | None = Field(default=None, max_length=64)
    text: str = Field(default="", max_length=2000)
    key: str = Field(default="", max_length=30)
    dy: int = Field(default=0, ge=-1000, le=1000)


class ControlRequest(BaseModel):
    mode: str = Field(pattern="^(agent|human)$")
    epoch: int = Field(ge=0)


class InputRequest(BaseModel):
    kind: str = Field(pattern="^(click|text|key|scroll)$")
    epoch: int = Field(ge=0)
    x: float = Field(default=0, ge=0, lt=1280)
    y: float = Field(default=0, ge=0, lt=800)
    text: str = Field(default="", max_length=2000)
    key: str = Field(default="", max_length=30)
    dy: int = Field(default=0, ge=-1000, le=1000)


def worker_headers(scope="owner"):
    token = os.environ.get("COMPUTER_TOKEN", "")
    if len(token) < 32:
        raise HTTPException(503, "Computer token not configured")
    return {"Authorization": "Bearer " + token, "X-Reign-Browser-Scope": scope}


async def worker(method: str, path: str, payload=None, *, scope="owner", team_protocol=False):
    try:
        response = await app.state.http.request(
            method, computer_url().rstrip("/") + path,
            headers=worker_headers(scope), json=payload,
        )
    except httpx.RequestError:
        raise HTTPException(503, "Computer worker unreachable")
    if team_protocol and response.headers.get("X-Reign-Team-Browser-Protocol") != "1":
        raise HTTPException(503, "The managed browser worker does not support the required team isolation protocol.")
    if response.status_code >= 400:
        try:
            code = response.json().get("code")
        except (ValueError, AttributeError):
            code = None
        if code in ACTION_MESSAGES:
            raise BrowserActionError(code)
        raise HTTPException(response.status_code, "Computer worker request failed")
    return response


@app.get("/healthz")
async def health():
    return {"status": "ok"}


@app.get("/api/security/status", dependencies=[Depends(authorize)])
async def security_status():
    """Truthful control-plane status. No secrets, patient data or diagnostic bodies.

    This endpoint is intentionally read-only. Draft policy simulations MUST NOT
    be represented as runtime enforcement or HIPAA compliance.
    """
    agent = getattr(app.state, "agent", None)
    encrypted_archive = bool(agent is not None and getattr(agent, "archive", None))
    return JSONResponse({
        "policy_enforcement": "not_active",
        "phi_pii_egress_protection": "not_active",
        "genesis_agent_execution": "disabled",
        "dynamic_mcp_registration": "disabled",
        "distributed_dispatch": "disabled",
        "conversation_storage": "encrypted_finished_turn_archive" if encrypted_archive
                                else "no_verified_archive",
        "langgraph_checkpoints": "process_local",
        "trace_storage": "in_memory_metadata_only",
        "identity": "single_admin",
        "status_note": "Draft policies cannot authorize agent or tool execution.",
    }, headers={"Cache-Control": "no-store"})


@app.get("/api/readyz", dependencies=[Depends(authorize)])
async def ready():
    try:
        client = await Client.connect(temporal_address(), namespace=NAMESPACE)
        await client.workflow_service.get_system_info(GetSystemInfoRequest())
        await worker("GET", "/healthz")
    except Exception:
        raise HTTPException(503, "Dependencies not ready")
    return {"status": "ready", "components": {"core": "ready", "temporal": "ready", "computer": "ready"}}


@app.get("/api/database/readyz", dependencies=[Depends(authorize)])
async def database_ready():
    """Read-only REIGN schema permission probe, never a migration endpoint."""
    from reign.database import probe_reign_database
    try:
        permitted = await probe_reign_database()
    except Exception:
        raise HTTPException(503, "REIGN database unavailable")
    if not permitted:
        raise HTTPException(503, "REIGN database role lacks schema access")
    return {"status": "ready", "schema": "reign"}


@app.get("/api/history/readyz", dependencies=[Depends(authorize)])
async def history_readiness():
    """Read-only probe; distinguish durable transcript from graph checkpoints."""
    if getattr(app.state.agent, "archive", None) is not None:
        return {"status": "ready", "storage": "encrypted_core_disk",
                "activation": "durable_transcript", "graph_checkpoints": "ephemeral"}
    from reign.history_readiness import history_ready
    if not await history_ready():
        raise HTTPException(503, "Durable history is not ready")
    return {"status": "preflight_passed", "storage": "encrypted_postgres",
            "activation": "disabled"}


@app.get("/api/history/conversations", dependencies=[Depends(authorize)])
async def history_conversations():
    """Authenticated Core-only list of thread identifiers; no message contents."""
    archive = getattr(app.state.agent, "archive", None)
    if archive is None:
        raise HTTPException(503, "History archive is not enabled")
    return {"conversations": archive.list_threads()}


@app.post("/api/sessions", dependencies=[Depends(authorize)])
async def open_session(data: OpenRequest):
    try:
        checked_url(data.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    sid = str(uuid.uuid4())
    try:
        client = await Client.connect(temporal_address(), namespace=NAMESPACE)
        result = await execute_owned_workflow(client, "OpenBrowser", {"id": sid, "url": data.url},
                                               id="reign-open-" + sid, task_queue=QUEUE)
        return result
    except Exception as error:
        raise workflow_http_error(error, uncertain=True) from None


@app.get("/api/sessions/active", dependencies=[Depends(authorize)])
async def active_session():
    return JSONResponse((await worker("GET", "/sessions/active")).json(),
                        headers={"Cache-Control": "no-store"})


@app.get("/api/sessions/{sid}", dependencies=[Depends(authorize)])
async def session(sid: uuid.UUID):
    return (await worker("GET", f"/sessions/{sid}")).json()


@app.get("/api/sessions/{sid}/frame", dependencies=[Depends(authorize)])
async def frame(sid: uuid.UUID):
    result = await worker("GET", f"/sessions/{sid}/frame")
    headers = {"Cache-Control": "no-store"}
    for name in ("X-Frame-Sequence", "X-Frame-Timestamp", "X-Session-ID"):
        if name in result.headers:
            headers[name] = result.headers[name]
    return Response(result.content, media_type="image/jpeg", headers=headers)


@app.get("/api/sessions/{sid}/observe", dependencies=[Depends(authorize)])
async def observe(sid: uuid.UUID, epoch: int):
    if epoch < 0:
        raise HTTPException(422, "Invalid control epoch")
    return (await worker("GET", f"/sessions/{sid}/observe?epoch={epoch}")).json()


@app.post("/api/sessions/{sid}/action", dependencies=[Depends(authorize)])
async def browser_effect(sid: uuid.UUID, data: BrowserEffectRequest):
    payload = data.model_dump(exclude_none=True, exclude_unset=True)
    # The no-text preflight rejects secret targets before ordinary fill data
    # can enter Temporal history. The activity rechecks the same fences.
    preflight = {key: value for key, value in payload.items() if key != "text"}
    await worker("POST", f"/sessions/{sid}/validate-action", preflight)
    try:
        client = await Client.connect(temporal_address(), namespace=NAMESPACE)
        return await execute_owned_workflow(client, "BrowserAction", {"id": str(sid), **payload},
            id="reign-action-" + str(uuid.uuid4()), task_queue=QUEUE)
    except Exception as error:
        raise workflow_http_error(error, uncertain=True) from None


@app.post("/api/sessions/{sid}/navigate", dependencies=[Depends(authorize)])
async def navigate(sid: uuid.UUID, data: NavigateRequest):
    try:
        checked_url(data.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        client = await Client.connect(temporal_address(), namespace=NAMESPACE)
        return await execute_owned_workflow(client, "NavigateBrowser",
            {"id": str(sid), "url": data.url, "epoch": data.epoch},
            id="reign-navigate-" + str(uuid.uuid4()), task_queue=QUEUE)
    except Exception as error:
        raise workflow_http_error(error, uncertain=True) from None


@app.post("/api/sessions/{sid}/control", dependencies=[Depends(authorize)])
async def control(sid: uuid.UUID, data: ControlRequest):
    return (await worker("POST", f"/sessions/{sid}/control", data.model_dump())).json()


@app.post("/api/sessions/{sid}/input", dependencies=[Depends(authorize)])
async def input_event(sid: uuid.UUID, data: InputRequest):
    return (await worker("POST", f"/sessions/{sid}/input", data.model_dump())).json()


@app.delete("/api/sessions/{sid}", dependencies=[Depends(authorize)])
async def close(sid: uuid.UUID):
    return (await worker("DELETE", f"/sessions/{sid}")).json()


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    thread_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    input_source: Literal["text", "voice"] = "text"


@app.get("/api/agent", dependencies=[Depends(authorize)])
async def agent_capabilities():
    return app.state.agent.capabilities()


@app.get("/api/voice", dependencies=[Depends(authorize)])
async def voice_status():
    return JSONResponse(voice_capabilities(), headers={"Cache-Control": "no-store"})


@app.post("/api/voice/offer", dependencies=[Depends(authorize)])
async def voice_offer(request: Request):
    return JSONResponse(await app.state.voice.offer(await read_offer(request)),
                        headers={"Cache-Control": "no-store"})

@app.get("/api/voiceover/capabilities", dependencies=[Depends(authorize)])
async def voiceover_service_capabilities():
    return JSONResponse(voiceover_capabilities(), headers={"Cache-Control": "no-store"})


@app.post("/api/voiceover/render", dependencies=[Depends(authorize)])
async def voiceover_render(data: VoiceoverRequest):
    from reign.voice import configuration as voice_configuration

    settings = voice_configuration()
    async with app.state.voiceover_slots:
        result = await render_voiceover(settings, **data.model_dump())
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


class LinkedInDraft(BaseModel):
    text: str = Field(min_length=1, max_length=3000)


class LinkedInApprovedPost(LinkedInDraft):
    author: str = Field(min_length=1, max_length=128)


@app.post("/internal/linkedin/preview", dependencies=[Depends(authorize)])
async def linkedin_preview(data: LinkedInDraft):
    from reign.linkedin_publishing import preview

    return preview(data.text)


@app.post("/internal/linkedin/publish", dependencies=[Depends(authorize)])
async def linkedin_publish(data: LinkedInApprovedPost):
    from reign.linkedin_publishing import publish

    return await publish(data.text, expected_author=data.author)


install_mail_routes(app, authorize)


@app.post("/api/chat", dependencies=[Depends(authorize)])
async def chat(data: ChatRequest):
    return app.state.agent.submit(data.message, str(data.thread_id) if data.thread_id else None,
                                  str(data.session_id) if data.session_id else None,
                                  input_source=data.input_source)


@app.get("/api/chat/{tid}", dependencies=[Depends(authorize)])
async def chat_state(tid: uuid.UUID):
    return app.state.agent.get(str(tid)).snapshot()


@app.post("/api/chat/{tid}/resume", dependencies=[Depends(authorize)])
async def chat_resume(tid: uuid.UUID):
    return await app.state.agent.resume(str(tid))


@app.post("/api/chat/{tid}/speech", dependencies=[Depends(authorize)])
async def chat_speech(tid: uuid.UUID, request: Request):
    run_id = await read_speech_request(request)
    result = await app.state.private_speech.plan(app.state.agent, str(tid), run_id)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.delete("/api/chat/{tid}", dependencies=[Depends(authorize)])
async def chat_delete(tid: uuid.UUID):
    return await app.state.agent.delete(str(tid))




class GenesisDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: str = Field(min_length=2, max_length=63)
    name: str = Field(min_length=1, max_length=120)
    capabilities: list[str] = Field(default_factory=list, max_length=12)
    agent_type: Literal["knowledge", "action"] = "knowledge"


def genesis_pilot():
    pilot = getattr(app.state, "genesis", None)
    if pilot is None:
        raise HTTPException(503, "Genesis draft registration unavailable")
    return pilot


@app.get("/api/genesis/status", dependencies=[Depends(authorize)])
async def genesis_status():
    return genesis_pilot().status()


@app.get("/api/genesis/agents", dependencies=[Depends(authorize)])
async def genesis_agents():
    return {"agents": genesis_pilot().list_drafts()}


@app.post("/api/genesis/preview", dependencies=[Depends(authorize)])
async def genesis_preview(data: GenesisDraftRequest):
    from reign.sovereign_registry import RegistryDenied
    try:
        return genesis_pilot().preview(data.agent_id, data.name, data.capabilities)
    except (RegistryDenied, ValueError):
        raise HTTPException(422, "Genesis request denied") from None


@app.post("/api/genesis/agents", dependencies=[Depends(authorize)])
async def genesis_register(data: GenesisDraftRequest):
    from reign.sovereign_registry import RegistryDenied
    try:
        return genesis_pilot().create_draft(data.agent_id, data.name, data.capabilities,
                                            data.agent_type)
    except (RegistryDenied, ValueError):
        raise HTTPException(422, "Genesis registration denied") from None

class GenesisUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    capabilities: list[str] = Field(default_factory=list, max_length=12)
    expected_revision: int = Field(ge=1)
    agent_type: Literal["knowledge", "action"] | None = None


class GenesisRevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)


class GenesisCloneRequest(GenesisRevisionRequest):
    new_agent_id: str = Field(min_length=2, max_length=63)


def genesis_lifecycle_error(error):
    from reign.genesis_pilot import DraftMissing, DraftConflict
    from reign.sovereign_registry import RegistryDenied
    if isinstance(error, DraftMissing):
        raise HTTPException(404, "Genesis draft not found") from None
    if isinstance(error, DraftConflict):
        raise HTTPException(409, "Genesis draft revision conflict") from None
    if isinstance(error, (RegistryDenied, ValueError)):
        raise HTTPException(422, "Genesis draft action denied") from None
    raise error


@app.get("/api/genesis/agents/{agent_id}", dependencies=[Depends(authorize)])
async def genesis_draft_detail(agent_id: str):
    try:
        return genesis_pilot().get_draft(agent_id)
    except Exception as error:
        genesis_lifecycle_error(error)


@app.put("/api/genesis/agents/{agent_id}", dependencies=[Depends(authorize)])
async def genesis_draft_update(agent_id: str, data: GenesisUpdateRequest):
    try:
        return genesis_pilot().update_draft(
            agent_id, data.name, data.capabilities, expected_revision=data.expected_revision,
            agent_type=data.agent_type)
    except Exception as error:
        genesis_lifecycle_error(error)


@app.delete("/api/genesis/agents/{agent_id}", dependencies=[Depends(authorize)])
async def genesis_draft_delete(agent_id: str, data: GenesisRevisionRequest):
    try:
        return genesis_pilot().delete_draft(agent_id, expected_revision=data.expected_revision)
    except Exception as error:
        genesis_lifecycle_error(error)


@app.post("/api/genesis/agents/{agent_id}/clone", dependencies=[Depends(authorize)])
async def genesis_draft_clone(agent_id: str, data: GenesisCloneRequest):
    try:
        return genesis_pilot().clone_draft(
            agent_id, data.new_agent_id, expected_revision=data.expected_revision)
    except Exception as error:
        genesis_lifecycle_error(error)


@app.get("/api/genesis/agents/{agent_id}/audit", dependencies=[Depends(authorize)])
async def genesis_draft_audit(agent_id: str):
    return {"events": genesis_pilot().audit_events(agent_id)}


# Genesis Studio control-plane definitions. No graph run, KB retrieval or
# agent activation endpoints are exposed by this release.
class GenesisKBDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kb_id: str = Field(min_length=2, max_length=63)
    name: str = Field(min_length=1, max_length=120)


class GenesisGraphDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    graph_id: str = Field(min_length=2, max_length=63)
    name: str = Field(min_length=1, max_length=120)
    spec: dict


class GenesisGraphAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: str = Field(min_length=2, max_length=63)


def genesis_catalog():
    from reign.genesis_catalog import GenesisCatalog
    # Catalog uses the same already-verified private Core disk and pilot identity.
    return GenesisCatalog(genesis_pilot())


def genesis_catalog_error(error):
    from reign.genesis_catalog import CatalogMissing, CatalogConflict
    from reign.genesis_pilot import DraftMissing
    if isinstance(error, (CatalogMissing, DraftMissing)):
        raise HTTPException(404, "Genesis catalog reference missing") from None
    if isinstance(error, CatalogConflict):
        raise HTTPException(409, "Genesis catalog definition already exists") from None
    if isinstance(error, ValueError):
        raise HTTPException(422, "Genesis catalog definition rejected") from None
    raise error


@app.get("/api/genesis/knowledge-bases", dependencies=[Depends(authorize)])
async def genesis_kb_list():
    return {"knowledge_bases": genesis_catalog().list_kbs()}


@app.post("/api/genesis/knowledge-bases", dependencies=[Depends(authorize)])
async def genesis_kb_create(data: GenesisKBDefinition):
    try:
        return genesis_catalog().create_kb(data.kb_id, data.name)
    except Exception as error:
        genesis_catalog_error(error)


class GenesisGraphTemplateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: Literal["knowledge_review", "approval_action"]
    agent_id: str = Field(min_length=2, max_length=63)
    kb_id: str = Field(min_length=2, max_length=63)


class GenesisGraphUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    spec: dict
    expected_revision: int = Field(ge=1)


@app.post("/api/genesis/graphs/generate", dependencies=[Depends(authorize)])
async def genesis_generate_graph(data: GenesisGraphTemplateRequest):
    try:
        return genesis_catalog().generate_graph(
            data.template, data.agent_id, data.kb_id)
    except Exception as error:
        genesis_catalog_error(error)


@app.get("/api/genesis/graphs/{graph_id}", dependencies=[Depends(authorize)])
async def genesis_graph_detail(graph_id: str):
    try:
        return genesis_catalog().get_graph(graph_id)
    except Exception as error:
        genesis_catalog_error(error)


@app.put("/api/genesis/graphs/{graph_id}", dependencies=[Depends(authorize)])
async def genesis_graph_update(graph_id: str, data: GenesisGraphUpdateRequest):
    try:
        return genesis_catalog().update_graph(
            graph_id, data.name, data.spec, data.expected_revision)
    except Exception as error:
        genesis_catalog_error(error)


@app.get("/api/genesis/graphs", dependencies=[Depends(authorize)])
async def genesis_graph_list():
    return {"graphs": genesis_catalog().list_graphs()}


@app.post("/api/genesis/graphs", dependencies=[Depends(authorize)])
async def genesis_graph_create(data: GenesisGraphDefinition):
    try:
        return genesis_catalog().create_graph(data.graph_id, data.name, data.spec)
    except Exception as error:
        genesis_catalog_error(error)


@app.post("/api/genesis/graphs/{graph_id}/assign", dependencies=[Depends(authorize)])
async def genesis_graph_assign(graph_id: str, data: GenesisGraphAssignment):
    try:
        return genesis_catalog().assign_draft(graph_id, data.agent_id)
    except Exception as error:
        genesis_catalog_error(error)


@app.get("/api/genesis/agents/{agent_id}/workflows", dependencies=[Depends(authorize)])
async def genesis_assigned_workflows(agent_id: str):
    try:
        return {"workflows": genesis_catalog().workflows_for_agent(agent_id),
                "runnable": False}
    except Exception as error:
        genesis_catalog_error(error)


# Guardrail Studio is a *draft simulation* plane only. The existing
# MCP/Computer execution gates retain their independent deny-by-default rules.
class GenesisPolicyDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy_id: str = Field(min_length=2, max_length=63)
    name: str = Field(min_length=1, max_length=120)
    allowed_tools: list[str] = Field(default_factory=list, max_length=3)
    blocked_tools: list[str] = Field(default_factory=list, max_length=14)
    allowed_hosts: list[str] = Field(default_factory=list, max_length=20)


class GenesisPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    allowed_tools: list[str] = Field(default_factory=list, max_length=3)
    blocked_tools: list[str] = Field(default_factory=list, max_length=14)
    allowed_hosts: list[str] = Field(default_factory=list, max_length=20)
    expected_revision: int = Field(ge=1)


class GenesisPolicySimulation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(min_length=2, max_length=80)
    url: str | None = Field(default=None, max_length=2048)


def genesis_policy_catalog():
    from reign.genesis_policies import GenesisPolicies
    return GenesisPolicies(genesis_pilot())


def genesis_policy_error(error):
    from reign.genesis_policies import PolicyMissing, PolicyConflict
    if isinstance(error, PolicyMissing):
        raise HTTPException(404, "Genesis policy draft not found") from None
    if isinstance(error, PolicyConflict):
        raise HTTPException(409, "Genesis policy draft revision conflict") from None
    if isinstance(error, ValueError):
        raise HTTPException(422, "Genesis policy draft rejected") from None
    raise error


@app.get("/api/genesis/policies", dependencies=[Depends(authorize)])
async def genesis_policy_list():
    return {"policies": genesis_policy_catalog().list(), "enforcement": "disabled"}


@app.post("/api/genesis/policies", dependencies=[Depends(authorize)])
async def genesis_policy_create(data: GenesisPolicyDefinition):
    try:
        return genesis_policy_catalog().create(**data.model_dump())
    except Exception as error:
        genesis_policy_error(error)


@app.get("/api/genesis/policies/{policy_id}", dependencies=[Depends(authorize)])
async def genesis_policy_detail(policy_id: str):
    try:
        return genesis_policy_catalog().get(policy_id)
    except Exception as error:
        genesis_policy_error(error)


@app.put("/api/genesis/policies/{policy_id}", dependencies=[Depends(authorize)])
async def genesis_policy_update(policy_id: str, data: GenesisPolicyUpdate):
    try:
        return genesis_policy_catalog().update(policy_id, **data.model_dump())
    except Exception as error:
        genesis_policy_error(error)


@app.post("/api/genesis/policies/{policy_id}/simulate", dependencies=[Depends(authorize)])
async def genesis_policy_simulate(policy_id: str, data: GenesisPolicySimulation):
    try:
        return genesis_policy_catalog().simulate(policy_id, data.tool, data.url)
    except Exception as error:
        genesis_policy_error(error)


@app.get("/api/genesis/policies/{policy_id}/audit", dependencies=[Depends(authorize)])
async def genesis_policy_audit(policy_id: str):
    try:
        return {"events": genesis_policy_catalog().audit(policy_id)}
    except Exception as error:
        genesis_policy_error(error)




# Node inventory plus a fixed self-test job. The node heartbeat uses a
# separate random token, not the administrator's CORE_TOKEN. No arbitrary
# commands, inference payloads, training data or provider work is dispatched.
class NodeEnrollRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_id: str = Field(min_length=2, max_length=63)
    kind: Literal["render", "aws", "azure", "onprem", "edge"]
    label: str = Field(min_length=1, max_length=120)
    capabilities: list[str] = Field(default_factory=list, max_length=12)


def node_registry():
    registry = getattr(app.state, "nodes", None)
    if registry is None:
        raise HTTPException(503, "Distributed node inventory unavailable")
    return registry


@app.get("/api/nodes", dependencies=[Depends(authorize)])
async def nodes_list():
    return {"nodes": node_registry().list_nodes(), "dispatch_enabled": False,
            "test_job_dispatch_enabled": True}


@app.post("/api/nodes/enroll", dependencies=[Depends(authorize)])
async def nodes_enroll(data: NodeEnrollRequest):
    from reign.distributed_nodes import NodeDenied
    try:
        return node_registry().enroll(**data.model_dump())
    except (NodeDenied, ValueError):
        raise HTTPException(422, "Node enrollment rejected") from None


@app.post("/api/nodes/{node_id}/token/rotate", dependencies=[Depends(authorize)])
async def node_token_rotate(node_id: str):
    from reign.distributed_nodes import NodeDenied
    try:
        return node_registry().rotate_token(node_id)
    except NodeDenied:
        raise HTTPException(404, "Node credential rotation denied") from None
    except ValueError:
        raise HTTPException(422, "Invalid node ID") from None


@app.post("/api/nodes/{node_id}/heartbeat")
async def node_heartbeat(node_id: str, request: Request):
    from reign.distributed_nodes import NodeDenied, heartbeat_body
    # Node credential is not a Core admin token and is never logged or returned.
    token = request.headers.get("x-node-token", "")
    try:
        apps = await heartbeat_body(request)
    except ValueError:
        raise HTTPException(422, "Invalid heartbeat") from None
    try:
        return node_registry().heartbeat(node_id, token, apps)
    except (NodeDenied, ValueError):
        raise HTTPException(401, "Node authentication denied") from None


@app.get("/api/nodes/route-preview/{capability}", dependencies=[Depends(authorize)])
async def node_route_preview(capability: str):
    try:
        return node_registry().route_preview(capability)
    except ValueError:
        raise HTTPException(422, "Node routing preview rejected") from None


@app.post("/api/nodes/{node_id}/disable", dependencies=[Depends(authorize)])
async def node_disable(node_id: str):
    from reign.distributed_nodes import NodeDenied
    try:
        return node_registry().disable(node_id)
    except (NodeDenied, ValueError):
        raise HTTPException(404, "Node not found") from None


@app.get("/api/node-jobs", dependencies=[Depends(authorize)])
async def node_jobs_list():
    return {"jobs": node_registry().list_jobs(), "arbitrary_dispatch_enabled": False,
            "training_dispatch_enabled": False}


@app.post("/api/nodes/{node_id}/jobs/test", dependencies=[Depends(authorize)])
async def node_test_job_create(node_id: str):
    from reign.distributed_nodes import NodeDenied
    try:
        return node_registry().create_connectivity_job(node_id)
    except NodeDenied:
        raise HTTPException(409, "Connectivity test could not be queued") from None
    except ValueError:
        raise HTTPException(422, "Invalid node ID") from None


@app.get("/api/nodes/{node_id}/jobs/next")
async def node_test_job_next(node_id: str, request: Request):
    from reign.distributed_nodes import NodeDenied
    try:
        token = request.headers.get("x-node-token", "")
        return node_registry().claim_next_job(node_id, token)
    except NodeDenied:
        raise HTTPException(401, "Node authentication denied") from None
    except ValueError:
        raise HTTPException(422, "Invalid node ID") from None


@app.post("/api/nodes/{node_id}/jobs/{job_id}/result")
async def node_test_job_result(node_id: str, job_id: str, request: Request):
    from reign.distributed_nodes import NodeDenied, test_result_body
    try:
        token = request.headers.get("x-node-token", "")
        result = await test_result_body(request)
        return node_registry().complete_connectivity_job(
            node_id, token, job_id, result["challenge"], result["passed"])
    except NodeDenied:
        raise HTTPException(401, "Node authentication denied") from None
    except ValueError:
        raise HTTPException(422, "Invalid test result") from None


@app.get("/api/node-rewards", dependencies=[Depends(authorize)])
async def node_rewards():
    return node_registry().list_rewards()

from reign.accounts import install as install_accounts, vault_tool
install_accounts(app, authorize)
