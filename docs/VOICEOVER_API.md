# REIGN voiceover API

This API exposes REIGN's server-side Realtime voice generation to authorized external tools. It is separate from the browser microphone and conversation routes: it reads a supplied script, has no conversation or workspace tools, and returns a rendered WAV plus its verified transcript. The OpenAI provider credential stays in Core.

## Endpoints

Both endpoints require a dedicated voiceover bearer key. The key has no access to Workspace, chat, browser control, or other REIGN APIs.

- `GET /api/voiceover/capabilities` lists modes, styles, voices, limits, format, and model.
- `POST /api/voiceover/render` renders a voiceover.

The AX service requires `REIGN_VOICEOVER_API_KEYS_JSON`, a JSON object of SHA-256 key hashes mapped to the literal scope label `voiceover`. Store the raw key only with the external tool that needs voiceover. Do not store it in source control, URLs, logs, or browser code. Rotate it by configuring the hash of a new random key and revoking the old hash.

Generate a key and its hash on a trusted operator machine:

```sh
python -c 'import hashlib,secrets; k="qv_"+secrets.token_urlsafe(32); print(k); print(hashlib.sha256(k.encode()).hexdigest())'
```

Put the hash in the AX service's private environment, for example:

```text
REIGN_VOICEOVER_API_KEYS_JSON={"<sha256-hex>":"voiceover"}
```

Never put the generated raw key or a real hash in Git, a public issue, or a client-side bundle.

## Render request

The request body is limited to 16 KiB. The text must be UTF-8, non-empty, and at most 3,000 characters. Preview mode is limited to 600 characters. The service accepts at most eight requests per minute per key and runs at most two provider jobs at once.

```http
POST /api/voiceover/render
Authorization: Bearer $VOICEOVER_API_KEY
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

The service does not rewrite the script. It checks the provider transcript against the supplied words and rejects output if they do not agree. Successful responses include `audio_base64` (mono, 24 kHz, 16-bit PCM in a WAV container), `transcript`, `duration_seconds`, the selected voice/style, and an audio SHA-256. Convert the audio or mux it into video in the calling tool.

## Example

```sh
curl -sS "$REIGN_AX_URL/api/voiceover/render" \
  -H "Authorization: Bearer $VOICEOVER_API_KEY" \
  -H "Content-Type: application/json" \
  --data '{"text":"Read the approved narration here.","mode":"preview","voice":"marin","style":"natural"}' \
  -o voiceover.json
```

A calling tool should decode `audio_base64`, retain the returned transcript for captions, and keep the AI voice disclosure visible to viewers. Provider credentials, script text, and audio are never written to REIGN logs or persistent storage by this API.


## Shareable Swagger contract

- Swagger UI: `GET /api/voiceover/docs`
- OpenAPI JSON: `GET /api/voiceover/openapi.json`

The documentation routes are public so they can be shared. The voiceover operations themselves still require an `Authorization: Bearer <voiceover-key>` header. The OpenAPI document contains only the external voiceover contract, not REIGN's internal routes.
