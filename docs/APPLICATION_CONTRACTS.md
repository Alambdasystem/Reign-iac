# Application contracts and acceptance

Docker build context is the repository root; Dockerfiles live at
`services/{core,temporal,computer,ax}/Dockerfile`. Bind `0.0.0.0:$PORT` (10000)
except Temporal gRPC (7233). Keep containers independent, one replica each in
this pilot. Application releases must not add credentials to images or Git.

## Core and UltraView AX (implemented pilot; release gates still apply)

UltraView now uses the approved v1 visual source recorded in `docs/design/`.
`GET /api/me` checks the human session and returns explicit capability flags.
`GET /api/status` uses that session to request real Core dependency readiness.
Neither exposes Core/Computer credentials. The older Bearer `/api/readyz` remains
available for deployment verification. The text composer supports explicit
workspace commands and LangGraph conversations. The voice implementation uses
WebRTC Realtime transport with mandatory delegation into that same LangGraph
conversation. See [VOICE.md](VOICE.md) for the contract and the separate provider,
browser, and physical-device acceptance requirements.

- Core consumes `TEMPORAL_ADDRESS`, namespace/task queue, `COMPUTER_URL`,
  `COMPUTER_TOKEN`, `CORE_TOKEN`. Use server-side authenticated requests.
- AX consumes `CORE_URL`, `CORE_TOKEN`, `AX_SESSION_KEY`. AX owns an authenticated
  browser session; service tokens must not be shipped in JavaScript, localStorage,
  URL query strings, screenshots or logs. Owner and Avatar Lab access use separate
  roles, secure HttpOnly session cookies and session-bound CSRF protection.
- `GET /api/voice` reports sanitized provider configuration. `configured` means
  server configuration is present, not that a provider connection has passed.
  `POST /api/voice/offer` validates and brokers an SDP offer with session/CSRF
  authorization in AX and service authorization in Core. Permanent OpenAI
  credentials remain in Core. Voice tool calls use the existing `/api/chat`
  routes, thread/session identity, and takeover fencing.
- AX `GET /healthz` returns `{ "status": "ok" }` for process readiness only.
- AX `GET /api/readyz`, authenticated by Bearer `CORE_TOKEN` for CI, checks actual
  dependencies and returns `{ "status": "ready", "components": {
  "core":"ready", "temporal":"ready", "computer":"ready" } }` only after
  a real Temporal RPC and authenticated worker readiness check succeed. Return
  503 on dependency failure, 401 without authentication. Do not hardcode success.
- Session actions (open, navigate, frame, takeover, input, handback, close) go
  through Core. Tie each session and frame to the authenticated human owner.
  Establish endpoint schemas before implementing the AX client and its tests.

### Owner and Avatar Lab access

`POST /login` accepts `password` and an optional `username`. An empty username,
`admin`, or `owner` retains the existing owner password flow. Named users are
configured in the private `AX_AVATAR_USERS_JSON` environment variable as an object
keyed by their lowercase username, with `display_name` and `password_hash` fields.
These accounts have the fixed `avatar` role; configuration cannot grant owner
access. Only a salted password verifier belongs in the service configuration.
Never place a real password or verifier in Git, images, CI fixtures or logs.
Create a verifier with `python scripts/hash_ax_password.py --output
/private/path/outside-this-repository`. The helper reads the password with a
hidden terminal prompt and writes a new mode-0600 file; automation can use
`--stdin` with redirected input. Passwords must contain at least 15 UTF-8 bytes.
Put the resulting verifier in the private environment JSON, then remove the
temporary verifier file after configuration. To revoke access, remove that
username; to change its password, replace its verifier and deploy the updated
environment. Existing sessions for that account then require a fresh login.

Login and `GET /api/me` return the authenticated username, display name, role,
capabilities and `landing_path`. Owners retain the existing workspace capabilities.
Avatar users land directly on `/avatar-lab`, before any workspace recovery calls,
and can use only their profile, the lab and logout. Owner API routes reject an
avatar session, including browser, saved accounts, chat, voice and Open STL
management. The Core pilot remains a single-owner workspace; this limited lab
role does not add multi-user data isolation to Core.

A separate `AX_NODE_MANAGER_USERS_JSON` environment variable accepts the same
named-user schema but grants the fixed `node_manager` role. This role lands on
`/nodes` and is allowed only to list nodes, preview routing, enroll nodes and
disable nodes, list node test jobs, and enqueue the fixed connectivity smoke job.
Every other protected route is denied by method and path at the AX boundary;
node-device heartbeats and test-job polling use their separate device token.
The role has no chat, voice, Genesis, browser, vault, training, rewards or
owner-console access.
Remove its username from this variable to revoke active sessions immediately;
rotate the verifier to invalidate sessions and require reauthentication. Keep
the generated password and verifier in private Render configuration only.

`AX_OWNER_USERS_JSON` accepts the same named-user schema but grants the full
`owner` role. Provision it only for explicitly authorized administrators, and
keep these accounts separate from Avatar Lab and node-manager accounts. Removing
an account or rotating its verifier revokes existing sessions on the next
request. The existing `AX_ADMIN_PASSWORD` owner login remains supported.
Only an owner can rotate an enrolled node's token. Rotation revokes the old
token immediately, clears online heartbeat and app-inventory state, and reveals
the new random token once for secure placement in the node's environment.

Sessions are signed and tracked by the current AX process. Logout revokes the
session on the server before clearing its cookies, so copying an old cookie does
not keep it valid. Sessions also expire after a process restart or account
verifier removal/rotation. Legacy owner cookies are rejected on first deployment
of this change; the owner signs in once again with the same password. Scaling AX
beyond its existing one process/one instance requires a shared session store.

Both interfaces expose **Log out**. Active-session logout requires same-origin
and CSRF validation; a same-origin request can clear an already expired cookie.
Avatar logout never closes the owner's browser or revokes the owner's Open STL
grants. The browser confirms server logout before showing a signed-out state,
releases avatar workers/model memory, and propagates sign-out to other tabs.

The Blueprint declares `AX_AVATAR_USERS_JSON` with `sync: false`. Because adding
such a field to an existing Blueprint does not provision its value, set the
private value separately on the existing AX service, preserving all other
environment variables. Promote the tested AX image through the same Blueprint;
do not create another service or change the compute plan for member access.

### Distributed node test jobs and credits

The node registry supports one fixed `connectivity-smoke` job type. The worker
reports its live Tailscale peer ping and authenticated HTTPS heartbeat with a
bounded nonce; it does not run shell text, arbitrary code, inference or training
data. Job claims require the node's random enrollment
token, use a 120-second lease and are idempotent on completion. A successful
smoke test adds one `node-credit` to the local ledger exactly once. Node credits
are internal accounting units only: they have no cash value and there is no
wallet, token contract or payout path. The Training page is a read-only readiness
view; real fine-tuning remains disabled. Capability routing remains preview-only.

### Browser session recovery

The Core workspace has one authenticated administrator and one active managed browser.
`GET /api/sessions/active` requires the AX login session (Core and Computer use
their existing service authorization) and returns `{"session":null}` or the
active session's public metadata. Responses are not cached. This discovery
contract must be replaced with per-owner filtering before adding multiple users.

On sign-in, AX first checks the tab's stored `reign-session` identifier. A missing,
invalid, or confirmed expired identifier triggers active-session discovery.
Recovery attaches a fresh live frame to the existing browser, preserving its
page, URL, control owner, and epoch. It does not open, navigate, close, or take
control of that session. Workspace actions stay disabled until restoration
finishes. A known `browser_occupied` HTTP 409 triggers read-only discovery and an
explicit explanation; the failed open request is never replayed automatically.

Conversation restoration is separate. If a stored `reign-thread` refers to a
confirmed expired browser and the run has finished, AX clears only the tab's
local conversation reference and explains that the next request starts a new
conversation. It sends no delete or cancel request. Running or paused threads
remain tracked; recovery never cancels another tab's graph work. Existing
ownership/epoch checks still govern all subsequent actions.

Acceptance must cover a second signed-in tab with empty session storage, an
expired stored session, preserved human takeover, fresh frames, and absence of
session mutations during discovery. These checks are distinct from deployed
voice and physical-device acceptance.

## Computer (experimental implementation exists)

The `reign/` code starts a Temporal worker and a private FastAPI service. It
accepts a single browser session, restricts HTTP to the exact Git High HTTPS
hostname, blocks WebSockets/downloads/popups, and has ownership epochs for human
input. Audit and test it before a release; a passing container smoke test is not
a full correctness/security assessment. This is not a general untrusted-code
sandbox or a multi-tenant browser service.

Current private endpoints require Bearer `COMPUTER_TOKEN`: `/healthz`,
`/sessions/{id}`, `/sessions/{id}/frame`, `/sessions/{id}/control`,
`/sessions/{id}/input`, and DELETE `/sessions/{id}`.

## E2E acceptance (automated CI plus separate human signoff)

The four-container smoke test exercises the real AX UI, Core, Temporal and Computer
against public Git High, including frame freshness, stale commands, cleanup and
restart recovery. It records JSON evidence and a screenshot. It does not replace
the following deployed acceptance or James's human signoff. Frames carry
`X-Session-ID`, `X-Frame-Sequence` and `X-Frame-Timestamp` through Core and AX.

1. Use the deployed AX URL in a real Playwright browser; authenticate James.
2. Submit **Open Git High** through AX. Capture the Core request/session ID and
   the actual Temporal workflow ID/run history and successful Computer activity.
3. Assert the worker reached `https://alambda-forge.onrender.com/`, valid HTTP
   status and rendered page content. Confirm fresh frames in AX, with changing
   frame sequence/timestamps; a cached screenshot is insufficient.
4. James clicks **Take control**. Record the control owner/epoch. Perform a safe
   real human click/scroll and observe the change in live frames. During takeover,
   queued/stale agent actions must be rejected. Do not enter private credentials
   while recordings are active.
5. James chooses **Return control**. Verify stale human input is rejected and a
   new authorized agent action succeeds. Automated takeover tests complement,
   but do not replace, James's observed human acceptance.
6. Close the session; verify browser resources are released. Restart Computer
   and verify honest expired-session behavior. Restart Temporal and verify
   persisted workflow history without duplicating browser actions.
7. Store redacted screenshots/trace, timestamps, image digests, workflow IDs,
   checks and failures. Report passed/failed/blocked separately for deployment,
   browser behavior, live viewing and human acceptance.


## LangChain / LangGraph agent

Core exposes authenticated `GET /api/agent`, `POST /api/chat`,
`GET /api/chat/{thread_id}`, `POST /api/chat/{thread_id}/resume`, and
`DELETE /api/chat/{thread_id}`. AX forwards these only with its signed login
cookie; writes also require same-origin CSRF verification. The OpenAI key never
reaches AX or the browser. `/api/agent.configured` is the configuration signal;
`/api/me.capabilities.ai_chat` identifies endpoint support, not provider readiness.

`POST /api/chat` accepts `input_source: "text" | "voice"`, defaulting to text.
The authenticated voice controller supplies voice for actual microphone turns;
its generated connection check retains the default. The current graph state
keeps that source across tool steps and resets it for each new turn. A fixed
server instruction explains that a spoken request reaches graph reasoning as
words, so REIGN must not mistake that representation for user typing or invent
details from a raw waveform she does not receive. The field does not change
tools, ownership, authorization or confirmation requirements.

Chat uses LangChain ChatOpenAI with the OpenAI Responses API, `store=false`,
serial tool calls and Workmates' configured model. LangGraph maintains messages,
conditional model/tool execution, checkpoints, and human-control interrupts.
Production Core starts a fixed private stdio MCP server using the official MCP
Python SDK. It verifies the discovered catalog against the same Pydantic schemas
used to bind LangChain StructuredTools. LangGraph invokes that connection;
Playwright runs in Computer through Temporal. The model cannot select a server,
command, owner, session or control epoch. The catalog consists of:

- `workspace_status`, `browser_status`, `open_browser`, `navigate_browser`;
- `browser_observe`, `browser_click`, `browser_fill`, `browser_press`, `browser_scroll`;
- `vault_status`, `vault_list_accounts`, `vault_request_account`,
  `vault_prepare_signup`, `vault_use_account`.

Only the request-bound session can be used. URL allowlisting and Temporal/worker
epoch fencing remain enforced. The tools do not provide arbitrary selectors,
JavaScript evaluation, shell commands, server registration or database access.
Playwright is the implementation behind this restricted MCP catalog, not an
unrestricted public Playwright MCP server.

Runs are asynchronous and expose actual node/tool events, text results and token
usage. No hidden reasoning or raw provider exceptions appear in traces. Return
control and explicitly resume to continue an interrupted navigation. Stop/new
chat cancels and deletes the conversation; it does not undo completed actions or
close the browser. Browser controls remain responsive during model requests.

Limits: sixteen tool steps per turn, 480 seconds per run, twelve turns per thread,
eight threads, two active runs, and thirty minutes idle lifetime. Checkpoints are
in memory on the single Core instance and reset on restart. Saved accounts use
the independent durable vault described below; this does not persist chats or
browser cookies. Durable PostgreSQL checkpoints remain pending restricted REIGN
DB access.

## Interactive browser actions

An observation contains bounded visible text and element references, never input
values. References expire after 60 seconds and are bound to the document, URL,
DOM state and control epoch. Each effect consumes its observation before acting.
A changed page or takeover requires a new observation. Generic fill rejects
password, OTP, token, hidden and file fields; Core performs a no-text preflight
before putting ordinary text into a Temporal action payload. The worker checks
again under its session lock immediately before the effect.

Browser activities have one attempt. An unknown action outcome halts the
graph turn instead of repeating a click or submission. Human verification,
credential reveal, account-registration submission and terms acceptance stop
for Take control. Sign-in and requested repository form submission can proceed
when their controls are unambiguous; success must be verified from a subsequent
observation. No tool treats filled credentials as an authenticated login.

Native Playwright routing groups HTTP redirects into one chain, so routing alone
is not the network boundary. Every managed context also uses a private loopback
CONNECT proxy that permits only approved HTTPS host/port pairs, including native
redirect connections. Credential injection narrows that proxy to the credential
origin and closes incompatible existing/in-flight tunnels. Chromium's implicit
loopback proxy bypass, HTTP/2 coalescing, QUIC and non-proxied WebRTC UDP are disabled. TLS stays
between the browser and website; the proxy never decrypts or records page data.
The existing BROWSER_PROXY override is rejected instead of replacing this gate.

Stop/end-call cancellation crosses the standard MCP cancellation notification
into the uniquely owned Temporal workflow. Cleanup is bounded and never cancels
another operation or retries the original effect. Already-dispatched browser
actions may complete; cancellation does not establish that an action was undone.

## Secure saved accounts

AX retains only Chat and Work navigation. Work includes an Accounts dialog with
Add, Use saved login, and Remove. The agent can request that secure dialog; it
cannot accept a password as a tool argument. Opening the dialog mutes an active
microphone and prevents starting or unmuting voice until it closes. Closing it
does not unmute automatically. Inputs are cleared after capture, closure,
authentication loss and page exit. Passwords do not enter chat or browser storage.

Authenticated account endpoints are `GET/POST /api/accounts`,
`DELETE /api/accounts/{id}` and `POST /api/accounts/{id}/use`. AX enforces the
existing signed cookie and same-origin CSRF rules, bounded bodies, no redirects
and fixed errors. Core derives the single administrator identity server-side.
Metadata returned to AX includes username; model metadata omits it. Duplicate
labels never silently overwrite credentials. Remove deletes only the vault
entry, not the external website account. Use saved login joins the same graph
thread and execution lease used by text and voice.

Vault persistence requires an actual dedicated mounted directory specified by
`REIGN_VAULT_DIR` and a separately managed base64 256-bit `REIGN_VAULT_KEY`.
Missing disk, invalid key, wrong key, corruption or unsafe filesystem objects
fail closed. There is no ephemeral fallback, automatic key generation or shared
database migration. AES-GCM authenticates encrypted account fields and their
record bindings. SQLite files are 0600 beneath a 0700 directory. Core's fixed-path
entrypoint prepares mount ownership and drops root before starting the service.

The model receives account IDs. A trusted MCP handler issues a one-use, 60-second
grant bound to account revision, owner, browser session, observation, origin and
epoch. Only that reference enters Temporal. Computer redeems it at the private
Core endpoint with its service authorization; the response is encrypted using a
separate `CREDENTIAL_CHANNEL_KEY` and authenticated context. The worker fills one
unambiguous, same-origin POST form under its control lock. It does not submit the
form as part of credential injection. Secret-bearing sessions restrict all
requests to the credential origin. Screenshots mask form fields and known
password echoes; public URLs omit queries/fragments, and model observations
redact known passwords, including normalized whitespace and encoded variants.

`vault_prepare_signup` creates a generated private credential in the vault,
returning metadata plus `external_account_created:false`. Required registration
submission, terms, MFA, CAPTCHA, passkeys and recovery still use human takeover.
Outlook and Microsoft Graph are deferred at James's request. The existing exact
Git High hostname restriction remains in place.

Acceptance distinguishes real browser/transport integration against a controlled
fixture with a scripted model, public Git High navigation, real provider tests,
and actual external account/repository creation. CI also tests Accounts UI,
one-use and wrong-context grants, secret exclusions, and account persistence
across new service/container and browser instances. Controlled fixture success
does not assert that a live external account or repository was created.

### Open STL owner workspace bridge

`/connect/openstl` is a top-level REIGN sign-in/consent page. The game starts a
five-minute device connection at `/api/openstl/connect`, displays a matching code,
and polls with a separate 256-bit device secret. Approval requires the existing
AX administrator cookie, exact AX Origin and CSRF token. Redemption is single-use.
The returned opaque access token stays in game memory, lasts at most one hour,
and is bound to the exact approved game origin (production HTTPS or the packaged
Android `https://localhost` WebView). Credentials and service tokens never cross
to Open STL. There is no refresh token, URL bearer, local-storage bearer or public
WebSocket tool invocation.

The pilot allows one owner connection. It must create its own browser; it cannot
attach the existing active browser. Browser and chat identifiers are server-owned
and cannot be provided by the game. The bridge exposes only this new thread,
its frame, bounded input, navigation, ownership control and task resume. It does
not expose accounts/history/admin endpoints. Agent tasks retain REIGN's existing
MCP tools (including authorized saved-account use), origin policy, human takeover,
epoch fencing and budgets. A browser must exist before a task starts so revocation
can stop that known browser even if the agent is running.

Disconnect, REIGN logout, expiry and graceful AX shutdown revoke the grant and
cancel its thread/close its browser. Failed cleanup is retried by the 15-second
sweeper; no replacement connection is approved while cleanup remains pending.
AX restarts lose in-memory grants, and an ungraceful crash can leave a browser to
be closed by the administrator in AX. This is intentionally a single-owner pilot,
not tenant isolation for multiple REIGN accounts.

The floating game workspace is private and is not sent to meeting participants.
Minimize preserves its connection and task; disconnect stops it. Top-level mobile
sign-in can interrupt a game call, so authenticate before joining a meeting.

## Workspace shared team area

The product display name is **Workspace**. Its AI participant remains **REIGN**,
pronounced **Rain**. The internal workspace ID stays `rain`; membership records,
room IDs, `team:rain:{room_id}` browser scopes and encryption bindings are
unchanged. This naming correction does not migrate or delete saved work.

Private voice, team speech and the default Avatar Lab preview use one shared
prepared REIGN portrait. It loads automatically, without model initialization;
only the exact versioned public atlas receives immutable browser caching.
Private mouth movement follows verified assistant output audio, never the
microphone. Team speech uses its own output meter and sentence expressions.
Private speech reuses that bounded sentence-expression schema through an
owner-only, CSRF-protected graph-run endpoint. Expression text must match the
server's current verified graph result exactly after whitespace normalization;
the annotation has no tools and cannot replace graph execution. A stale run is
rejected, while optional annotation failures retain neutral verified narration.
Annotation runs alongside private narration and cannot delay its first sentence.
Late cues apply only to exact unplayed text fully contained in one verified
annotation span; an already audible sentence keeps its current expression.
These cues do not supply word/phoneme timestamps or a phoneme-based lip model.
Audio remains usable if the portrait fails to load. Interruption, call end,
logout and navigation clear the appropriate playback and renderer state.

The optional Lab editor keeps custom photos and crop settings in bounded,
account-scoped storage on that browser. A saved custom experiment restores as
a still image until neural editing starts. It does not replace REIGN's shared
identity or sync devices, and closing the editor releases the heavy worker.

Workspace's primary microphone control streams continuously through WebRTC to
the Realtime model. It stays on across utterances until muted, stopped or the
connection ends. Server voice activity detection identifies turns and supports
interruptions; it does not make the browser record and upload twenty-second
clips. Each call is bound to the signed-in member, room and live viewer lease.
The server retains its provider call ID and closes it on Off, room leave,
membership revocation, presence expiry and shutdown. A client-known call UUID
makes cancellation during negotiation safe. The provider's one-hour session
limit is a connection lifetime, not a recording or utterance duration.

Live requests enter only the room-authorized assistant path; they never invoke
owner-only chat, browser or account endpoints. The voice client forwards the
model's delegated request as text with a server-validated live call binding.
This is voice provenance, not a claim that Core independently verified a raw
recording. The existing Dictate path still requires a short-lived exact-text
provider transcription receipt. The ordinary messages API cannot supply live
call identifiers. Durable receipt lookup precedes ephemeral state validation
so uncertain submissions can confirm their original result without replay.

The initiating caller narrates the room's exact answer and model expressions
over the existing Realtime connection, using the real output clock for its
portrait. It skips that same reply's cached audio. For other room viewers,
speech clips are reserved and generated in the background without blocking the
live caller. Each pending audio read rechecks room authorization after waiting.
The clip player prefetches at most one future clip. Stopping one call cancels
only its own unfinished request, preserving typed tasks and other members.

See [TEAM_WORKSPACE.md](TEAM_WORKSPACE.md) for `/team`, employee authorization,
saved rooms and documents, bounded calls and explicit image sharing, the
server-generated speech/portrait player, and the separately scoped shared
browser. This feature uses the existing private Core disk and requires a staged
Computer-before-Core/AX promotion. Its feature flags and provider gates are
documented there. CI, actual provider acceptance, live deployment checks, and
physical-device acceptance remain separate claims.
