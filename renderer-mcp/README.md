# renderer-mcp — MCP server in front of the Interpreting Interpreter reel renderer

Step 2 (full reels from a validated package, Daniel TTS on the server, job pattern): see **DEPLOY.md → Step 2** for the tool schema, image rules and an example prompt.
Tools: `parse_lay_script`, `search_images`, `stage_package`, `start_render`, `render_job_status`, `review_render`, `render_package` (one-step, needs `script_approved`), `get_sample_package`, plus the step-1 tools below. Step 3 (staged workflow, review_render, picture-variety rule): see **DEPLOY.md → Step 3**.

When ChatGPT drafts the article first, run the summarizer with `--no-video-script` (`summarize_pdf(..., include_video_script=False)`). That leaves out the on-camera Video Script table. The narration for the staged tools is the Video Script (formerly called the Lay Academic script). See [docs/chatgpt-workflow.md](../docs/chatgpt-workflow.md).

A ChatGPT workspace agent (or any MCP client) can call two tools:

| Tool | Args | What it does |
|---|---|---|
| `renderer_status()` | none | ffmpeg version, renderer version (sha of `render.py`), fixture present, whether a render is running |
| `render_benson_row_one()` | none | In a fresh isolated job folder, runs the fixed renderer command on **row 1** of the saved Benson project with the saved voiceover, returns a private, time-limited, HMAC-signed MP4 download URL + duration/resolution |

No shell, no paths, no parameters: the tool schemas have empty `properties`. One render at a time (a second call fails fast with "already running").

## What is wrapped
- **Renderer** = `renderer/render.py` (+ `check.py`, fonts, logo), a vendored copy of `/workspace/cvt/tools/video/` (the generic port of the Benson v5 renderer; Pillow frames → ffmpeg, 1080×1920, 30 fps, narration mastered to −14 LUFS). Unmodified. Fixed command (`app/renderer.py`):
  `python renderer/render.py <job>/project.json --out <job>/out --name benson_row1 --jobs N`
- **Fixture** = `fixtures/benson/`: `project.json` + `script.json` + `images/` from `/workspace/elevenlabs_trial/benson/` (identical to the Benson "codex-v1/v5 port" project), `tts_xai/` = saved xAI "leo" voiceover from `interpreter-articles/70_12_Benson/video_v5/tts` (**default "saved audio"**), `tts_daniel/` = saved ElevenLabs Daniel clips (`FIXTURE_AUDIO=daniel`). The audio choice is a server env var, never a tool argument. This public checkout commits the JSON only; `images/`, `tts_xai/`, and `tts_daniel/` are not in git (see `fixtures/benson/README.md`).
- "Row one" = first script row (opening ~12 s: Asael Smith / Age of Reason, 3 shots) + the 3 s end card ≈ 14.6 s. The server derives a one-row project (row-1 script, row-1 scenes, row-1 audio) inside the job folder; the saved project files are never modified.

## Config (env vars)
| Var | Required | Notes |
|---|---|---|
| `MCP_AUTH_TOKEN` | yes* | ≥24 chars. Bearer token for `/mcp`. `openssl rand -hex 32` |
| `PUBLIC_BASE_URL` | yes (cloud) | e.g. `https://renderer.example.com`; used for download links and Host allow-list |
| `SIGNING_SECRET` | no | HMAC key for download links; default derived from the token |
| `DOWNLOAD_TTL_SECONDS` | no | default 604800 (7 days). Links only survive scale-to-zero/restarts when `GCS_BUCKET` is set |
| `GCS_BUCKET` | no | private Cloud Storage bucket; finished MP4s + meta.json are uploaded to `jobs/<job_id>/` and `/downloads` falls back to it when the local job folder is gone. Empty = local-only (dev/tests). Uses the service account's default credentials |
| `TTS_CACHE_DIR` | no | default `/tmp/renderer-tts-cache`. Local layer of the automatic narration cache; the GCS layer is `tts-cache/<sha256>.{mp3,json}` in `GCS_BUCKET`. A row is reused when voice, model, output format, seed, voice settings, its spoken text and the neighbouring rows' spoken text are unchanged; `render_job_status` reports `tts_cache_hits` / `tts_cache_misses`. `TTS_CACHE_DISABLED=1` turns the local layer off |
| `JOB_RETENTION_SECONDS` | no | default 3600; old job folders are deleted on the next render |
| `FIXTURE_AUDIO` | no | `xai` (default) or `daniel` |
| `RENDER_JOBS` | no | parallel frame workers, default min(4, CPUs) |
| `RENDER_TIMEOUT_SECONDS` | no | default 600 |
| `ELEVENLABS_API_KEY` | no | Daniel TTS and the `review_render` listen-through (ElevenLabs Scribe). The key needs the `speech_to_text` permission; without it that one check is skipped. The value is never returned by a tool. |
| `ELEVENLABS_STT_MODEL` | no | Listen-through model. Default `scribe_v2`; falls back to `scribe_v1`. |
| `PORT`, `JOBS_DIR`, `EXTRA_ALLOWED_HOSTS` | no | 3000, /tmp/renderer-jobs |
| `OAUTH_AUTHORIZATION_SERVER`, `OAUTH_JWKS_URL` (or `OAUTH_PUBLIC_KEY_PEM`), `OAUTH_AUDIENCE`, `OAUTH_REQUIRED_SCOPE` | no | OAuth 2.1 resource-server mode, additive to the bearer token |
`*` or OAuth settings, or `ALLOW_NO_AUTH=1` (local testing only; the server refuses to start with no auth otherwise).

## Auth
- `/mcp` requires `Authorization: Bearer <MCP_AUTH_TOKEN>` (constant-time compare). Missing/wrong → 401 + `WWW-Authenticate`.
- OAuth-ready: set the `OAUTH_*` vars and the server validates RS256/ES256 JWTs (issuer, audience, expiry, scope), serves `/.well-known/oauth-protected-resource` (RFC 9728) and advertises it in `WWW-Authenticate`. It is a *resource server* only; you still need an authorization server (Auth0, Clerk, Cloudflare Access, etc.) that supports what ChatGPT requires (CIMD/DCR + PKCE, `resource` echo): https://developers.openai.com/plugins/build/auth
- **Built-in OAuth 2.1 authorization server** (set `OAUTH_SIGNING_KEY`): DCR + CIMD + PKCE S256 + rotating refresh tokens; the authorize page asks for MCP_AUTH_TOKEN as the access key. See DEPLOY.md. (ChatGPT cannot send a static bearer header.)
- `/healthz` is open; `/downloads/<job>?exp=&sig=` is open but needs a valid unexpired HMAC signature (job id is 32 hex chars; anything else → 403).
- DNS-rebinding protection: only `PUBLIC_BASE_URL`'s host and localhost are accepted as `Host`.

## Run locally
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt     # needs ffmpeg + ffprobe on PATH
MCP_AUTH_TOKEN=$(openssl rand -hex 32) PUBLIC_BASE_URL=http://127.0.0.1:3000 .venv/bin/python -m app.server
.venv/bin/python tests/e2e_client.py          # full MCP-client test (starts its own server, random token)
.venv/bin/python tests/test_oauth_jwt.py      # OAuth JWT validation unit test
```
## Docker
```
docker build -t renderer-mcp .
docker run --rm -p 3000:3000 -e MCP_AUTH_TOKEN=... -e PUBLIC_BASE_URL=http://localhost:3000 renderer-mcp
```
(Not built on the Kyler box: no docker/podman there. The Dockerfile is `python:3.13-slim` + apt `ffmpeg`, runs as non-root, healthcheck on `/healthz`.)

## Notes / limits
- Job files live in `JOBS_DIR` (ephemeral container disk). On hosts that scale to zero or run several instances, a download link only works while the same instance is alive: pin to **1 instance** and don't scale to zero during use (or add object storage later).
- Step 2 is built (see DEPLOY.md). Originally planned as: `render_package(...)` accepting a *validated* render package (schema-checked JSON + images, with the ChatGPT `openai/fileParams` file-input mechanism https://developers.openai.com/plugins/reference), and Daniel via the server-side ElevenLabs key.

### Image notes and captions

Narration captions use the lower position by default. Put image identification and illustrative-image caveats in optional `image_note` fields on rows or extra shots. They appear under “Image notes for the video description” in the approval script, never as on-screen notes. Keep any required credit/licence information in the end-card credits and include it in the publish description where needed. Deliberate quote-card text, the logo, and the outro remain unchanged.
