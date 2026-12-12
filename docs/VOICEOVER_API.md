# REIGN voiceover API

This public API exposes REIGN's server-side Realtime voice generation to external tools. It accepts a supplied script and returns a rendered WAV plus the provider transcript. It is separate from browser microphone and conversation routes: it has no chat, workspace, browser-control, or agent tools. The OpenAI provider credential stays in Core.

## Endpoints

No API key or bearer token is required.

- `GET /api/voiceover/capabilities` lists modes, styles, voices, limits, format, and model.
- `POST /api/voiceover/render` renders a voiceover.

The render endpoint allows at most eight requests per minute for each observed client IP in each running AX process. This is an in-memory limit; multiple service instances have independent counters. Request bodies are limited to 16 KiB. Preview mode accepts up to 600 characters; voiceover mode accepts up to 3,000 characters.

Because the endpoint is public, anyone who discovers its URL can submit scripts and use the service's voice-generation capacity. Do not send private or sensitive scripts. The service does not write request text or audio to REIGN logs or persistent storage.

## Render request

```http
POST /api/voiceover/render
Content-Type: application/json
```

```json
{
  "text": "Read the approved narration here.",
  "mode": "voiceover",
  "voice": "marin",
  "style": "documentary"
}
```

- Modes: `preview` (up to 600 characters) and `voiceover` (up to 3,000).
- Voices: `marin`, `cedar`, `coral`, `ash`, `verse`, and `sage`.
- Styles: `natural`, `documentary`, `technical`, and `energetic`.

The service reads the supplied script without rewriting it. It checks the provider transcript against the supplied words and rejects output if they do not agree. Successful responses include `audio_base64` (mono, 24 kHz, 16-bit PCM in a WAV container), `transcript`, `duration_seconds`, selected voice and style, and an audio SHA-256. Decode the audio or mux it into video in the calling tool. Keep the AI-voice disclosure visible to viewers.

## Example

```sh
curl -sS "$REIGN_AX_URL/api/voiceover/render" \
  -H "Content-Type: application/json" \
  --data '{"text":"Read the approved narration here.","mode":"preview","voice":"marin","style":"natural"}' \
  -o voiceover.json
```

## Shareable API contract

- Swagger UI: `GET /api/voiceover/docs`
- OpenAPI JSON: `GET /api/voiceover/openapi.json`

The OpenAPI document describes the public voiceover contract only; it does not expose REIGN's internal routes.
