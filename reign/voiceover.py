"""External, scoped Realtime voiceover rendering for REIGN tools.

The public AX credential is voiceover-only. Provider credentials remain in Core.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import struct
import time
import unicodedata
import wave
from collections import defaultdict, deque
from io import BytesIO
from urllib.parse import quote, urlsplit, urlunsplit

from fastapi import HTTPException
from websockets.asyncio.client import connect

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

class VoiceoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=3000)
    mode: Literal["preview", "voiceover"] = "voiceover"
    voice: Literal["marin", "cedar", "coral", "ash", "verse", "sage"] = "marin"
    style: Literal["natural", "documentary", "technical", "energetic"] = "natural"

VOICE_CHOICES = ("marin", "cedar", "coral", "ash", "verse", "sage")
STYLES = {
    "natural": "Read the provided script exactly as written. Sound clear, warm, and conversational, with natural pacing.",
    "documentary": "Read the provided script exactly as written. Use a grounded, confident documentary narration, measured pacing, and restrained emphasis.",
    "technical": "Read the provided script exactly as written. Sound precise, calm, and approachable. Clearly articulate technical terms and acronyms.",
    "energetic": "Read the provided script exactly as written. Sound engaged and lively, while keeping a natural human pace and avoiding announcer clichés.",
}
MODES = {"preview": 600, "voiceover": 3000}
MAX_AUDIO_BYTES = 12 * 1024 * 1024
REQUESTS_PER_MINUTE = 8
WINDOW_SECONDS = 60
MAX_PENDING = 2
MODEL = "gpt-realtime-2.1-mini"

class VoiceoverError(HTTPException):
    def __init__(self, status_code, code, detail):
        self.code = code
        super().__init__(status_code, detail)

async def voiceover_error_response(request, error):
    from fastapi.responses import JSONResponse
    return JSONResponse({"code": error.code, "detail": error.detail},
                        status_code=error.status_code,
                        headers={"Cache-Control": "no-store"})

def _key_hashes():
    raw = os.environ.get("REIGN_VOICEOVER_API_KEYS_JSON", "")
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, dict) or not data:
        raise VoiceoverError(503, "voiceover_not_configured",
                             "The voiceover service is not configured.")
    hashes = []
    for digest, label in data.items():
        if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or not isinstance(label, str) or label != "voiceover"):
            raise VoiceoverError(503, "voiceover_invalid_configuration",
                                 "The voiceover service configuration needs attention.")
        hashes.append(digest)
    return hashes

def authorize_token(authorization):
    token = authorization.removeprefix("Bearer ").strip() if isinstance(authorization, str) else ""
    if len(token) < 32 or len(token) > 256:
        raise VoiceoverError(401, "voiceover_unauthorized", "A valid voiceover API key is required.")
    supplied = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if not any(hmac.compare_digest(supplied, candidate) for candidate in _key_hashes()):
        raise VoiceoverError(401, "voiceover_unauthorized", "A valid voiceover API key is required.")
    return supplied

class VoiceoverLimiter:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.by_key = defaultdict(deque)

    async def acquire(self, key_id):
        now = time.monotonic()
        async with self.lock:
            bucket = self.by_key[key_id]
            while bucket and now - bucket[0] >= WINDOW_SECONDS:
                bucket.popleft()
            if len(bucket) >= REQUESTS_PER_MINUTE:
                raise VoiceoverError(429, "voiceover_rate_limited",
                                     "Voiceover request limit reached. Try again in a minute.")
            bucket.append(now)
            if len(self.by_key) > 128:
                for stale in [key for key, values in self.by_key.items()
                              if not values or now - values[-1] >= WINDOW_SECONDS]:
                    self.by_key.pop(stale, None)

def capabilities():
    return {"service": "reign-voiceover", "provider": "reign_realtime",
            "model": MODEL, "modes": MODES, "voices": list(VOICE_CHOICES),
            "styles": list(STYLES), "formats": ["wav"],
            "max_characters": max(MODES.values()), "ai_voice_disclosure_required": True}

def _normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.findall(r"[\w]+", text, flags=re.UNICODE))

def _wav(pcm):
    if not pcm or len(pcm) % 2:
        raise VoiceoverError(502, "voiceover_invalid_audio", "Voice service returned invalid audio.")
    samples = memoryview(pcm).cast("h")
    if not samples or max(samples) - min(samples) < 20:
        raise VoiceoverError(502, "voiceover_silent_audio", "Voice service returned silent audio.")
    output = BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(24000)
        stream.writeframes(pcm)
    return output.getvalue()

async def render(settings, *, text, mode, voice, style):
    if mode not in MODES or voice not in VOICE_CHOICES or style not in STYLES:
        raise VoiceoverError(422, "voiceover_invalid_options",
                             "Choose a supported mode, voice, and style.")
    if not isinstance(text, str) or not text.strip() or len(text) > MODES[mode]:
        raise VoiceoverError(422, "voiceover_invalid_text",
                             f"Text must contain 1 to {MODES[mode]} characters for {mode} mode.")
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise VoiceoverError(422, "voiceover_invalid_text", "Text must be valid UTF-8.") from None
    if "\x00" in text:
        raise VoiceoverError(422, "voiceover_invalid_text", "Text contains an unsupported character.")

    base = settings["base"].rstrip("/")
    parsed = urlsplit(base)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    path = parsed.path.rstrip("/") + "/realtime"
    url = urlunsplit((scheme, parsed.netloc, path, "model=" + quote(MODEL), ""))
    pcm = bytearray()
    transcript = []
    try:
        async with connect(url, additional_headers={"Authorization": "Bearer " + settings["key"]},
                           open_timeout=12, close_timeout=3, ping_interval=20,
                           max_size=2 * 1024 * 1024) as ws:
            first = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if first.get("type") != "session.created":
                if first.get("type") == "error":
                    raise VoiceoverError(503, "voiceover_provider_unavailable",
                                         "Realtime voice could not start.")
                raise VoiceoverError(502, "voiceover_provider_protocol",
                                     "Realtime voice returned an unexpected session response.")
            await ws.send(json.dumps({"type": "session.update", "session": {
                "type": "realtime",
                "output_modalities": ["audio"],
                "instructions": STYLES[style],
                "audio": {"output": {"voice": voice,
                                      "format": {"type": "audio/pcm", "rate": 24000}}}
            }}))
            while True:
                event = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if event.get("type") == "error":
                    raise VoiceoverError(503, "voiceover_provider_unavailable",
                                         "Realtime voice rejected the voiceover request.")
                if event.get("type") == "session.updated":
                    break
            await ws.send(json.dumps({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user",
                "content": [{"type": "input_text",
                             "text": "Read this script aloud verbatim. Do not add or omit any words.\n\n" + text}]
            }}))
            await ws.send(json.dumps({"type": "response.create", "response": {
                "output_modalities": ["audio"],
                "instructions": STYLES[style],
                "audio": {"output": {"voice": voice,
                                      "format": {"type": "audio/pcm", "rate": 24000}}}
            }}))
            deadline = time.monotonic() + 120
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise VoiceoverError(504, "voiceover_timeout", "Voiceover generation timed out.")
                event = json.loads(await asyncio.wait_for(ws.recv(), timeout=remaining))
                kind = event.get("type")
                if kind == "error":
                    raise VoiceoverError(503, "voiceover_provider_unavailable",
                                         "Realtime voice could not complete the request.")
                if kind == "response.output_audio.delta":
                    try:
                        chunk = base64.b64decode(event.get("delta", ""), validate=True)
                    except (ValueError, TypeError):
                        raise VoiceoverError(502, "voiceover_invalid_audio",
                                             "Voice service returned invalid audio.") from None
                    if len(pcm) + len(chunk) > MAX_AUDIO_BYTES:
                        raise VoiceoverError(413, "voiceover_audio_too_large",
                                             "Generated audio exceeds the service size limit.")
                    pcm.extend(chunk)
                elif kind == "response.output_audio_transcript.delta":
                    transcript.append(event.get("delta", ""))
                elif kind == "response.output_audio_transcript.done":
                    transcript = [event.get("transcript", "")]
                elif kind == "response.done":
                    response = event.get("response", {})
                    if response.get("status") != "completed":
                        raise VoiceoverError(502, "voiceover_incomplete",
                                             "Voice service did not finish the voiceover.")
                    break
    except VoiceoverError:
        raise
    except TimeoutError:
        raise VoiceoverError(504, "voiceover_timeout", "Voiceover generation timed out.") from None
    except Exception:
        raise VoiceoverError(503, "voiceover_provider_unavailable",
                             "Realtime voice is temporarily unavailable.") from None

    spoken = "".join(transcript).strip()
    if not spoken or _normalize(spoken) != _normalize(text):
        raise VoiceoverError(502, "voiceover_transcript_mismatch",
                             "Spoken transcript did not match the supplied script; no audio was returned.")
    audio = _wav(bytes(pcm))
    return {"mode": mode, "voice": voice, "style": style, "model": MODEL, "ai_generated": True,
            "format": "wav", "sample_rate": 24000, "channels": 1,
            "duration_seconds": round(len(pcm) / 48000, 2),
            "transcript": spoken,
            "sha256": hashlib.sha256(audio).hexdigest(),
            "audio_base64": base64.b64encode(audio).decode("ascii")}
