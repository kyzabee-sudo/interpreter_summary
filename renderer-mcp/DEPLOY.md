# Cloud Run deploy — renderer-mcp

- **Deployed:** 2026-12-06 (revision renderer-mcp-00007-djw: OAuth 2.1 + step 2 render_package, flattened schemas)
- **GCP project:** `boxwood-veld-512615-p5` (display name interpreter-renderer), account kyzabee@gmail.com
- **Region:** us-central1
- **Service:** `renderer-mcp`
- **Base URL:** https://renderer-mcp-288663229745.us-central1.run.app
- **MCP endpoint:** https://renderer-mcp-288663229745.us-central1.run.app/mcp (streamable HTTP, `Authorization: Bearer <token>`)
- **Health check:** `/health` (note: Cloud Run's front end reserves `/healthz` on *.run.app and returns its own 404; the app serves both)
- **Secret:** Secret Manager `renderer-mcp-token` → env `MCP_AUTH_TOKEN` (runtime SA 288663229745-compute@developer.gserviceaccount.com has secretAccessor)
- **Settings:** max-instances 1, min-instances 0, cpu 2, memory 4Gi, `--no-cpu-throttling` (CPU stays on so background renders run between requests; instance-based billing, still scales to zero), timeout 600 s, concurrency 80, env RENDER_JOBS=2, allow unauthenticated (the app does its own bearer auth; /downloads links are HMAC-signed, 7 days (`DOWNLOAD_TTL_SECONDS=604800`); the signing key is derived from `MCP_AUTH_TOKEN` (Secret Manager), so it is stable across restarts)
- **Secret:** Secret Manager `renderer-mcp-signing-key` → env `OAUTH_SIGNING_KEY` (HMAC root for OAuth client_ids, codes and JWTs; same runtime SA has secretAccessor)
- **Secret:** Secret Manager `elevenlabs-api-key` → env `ELEVENLABS_API_KEY` (Kyler's key; same SA has secretAccessor)
- **Env:** `PUBLIC_BASE_URL` = the base URL above. `ALLOW_NO_AUTH` is NOT set.
- **Read the token:** `gcloud secrets versions access latest --secret=renderer-mcp-token` (never paste it into chat or logs)

## Redeploy
```
export PATH=$PATH:/home/box/google-cloud-sdk/bin
cd /workspace/renderer-mcp
gcloud run deploy renderer-mcp --source . --region us-central1 --max-instances 1 --min-instances 0 --cpu 2 --memory 4Gi \
  --timeout 600 --concurrency 80 --no-cpu-throttling --allow-unauthenticated \
  --set-secrets MCP_AUTH_TOKEN=renderer-mcp-token:latest,OAUTH_SIGNING_KEY=renderer-mcp-signing-key:latest,ELEVENLABS_API_KEY=elevenlabs-api-key:latest \
  --set-env-vars PUBLIC_BASE_URL=https://renderer-mcp-288663229745.us-central1.run.app,RENDER_JOBS=2,GCS_BUCKET=boxwood-veld-512615-p5-renderer-artifacts,DOWNLOAD_TTL_SECONDS=604800
```
`.gcloudignore` keeps .venv, tests, logs, mp4s out of the build upload.

## OAuth 2.1 (for ChatGPT "Add custom MCP server" → Authentication: OAuth)
Built in (`app/oauth.py`), stateless, so it survives scale-to-zero:
- 401 on /mcp → `WWW-Authenticate: Bearer resource_metadata="<base>/.well-known/oauth-protected-resource", scope="renderer"`
- `/.well-known/oauth-protected-resource` (resource `<base>/mcp`, authorization server `<base>`); `/.well-known/oauth-authorization-server` and `/.well-known/openid-configuration`
  advertise `/authorize`, `/token`, `/register`, S256 only, authorization_code + refresh_token, auth method `none`, CIMD supported, RFC 9207 `iss` in every authorization response
  (so ChatGPT uses the stable redirect `https://chatgpt.com/connector_platform_oauth_redirect`).
- Clients: DCR (`POST /register`, client_id = HMAC-signed blob holding the redirect URIs) or ChatGPT's CIMD `https://chatgpt.com/oauth/client.json`. Redirects only on https://chatgpt.com, https://chat.openai.com, or http://localhost / 127.0.0.1.
- `/authorize` page "Interpreter Renderer: authorize ChatGPT": one password field; the **access key is the `renderer-mcp-token` secret**. Wrong key: 1.5 s delay; 10 failures per IP or 100 overall in 15 min → 429.
- Codes: 5 min, single use, bound to client + redirect_uri + PKCE challenge + resource + scope. Access tokens: HS256 JWT, 1 h, aud = resource. Refresh tokens: 90 days, rotating (single use per instance).
- Revoke everything: rotate `renderer-mcp-token` (tokens carry a fingerprint of it) or `renderer-mcp-signing-key`, then redeploy. Static bearer = same token still works for scripts.

## Test against the live service
`MCP_TOKEN=$(gcloud secrets versions access latest --secret=renderer-mcp-token) BASE=<base url> .venv/bin/python tests/oauth_flow.py` (27 checks; without BASE it runs locally)
`MCP_TOKEN=$(gcloud secrets versions access latest --secret=renderer-mcp-token) BASE=<base url> .venv/bin/python tests/remote_check.py`
(Last run 2026-12-06 after the OAuth deploy: oauth_flow 27/27, remote_check all pass; row-one render ~58 s, MP4 1080x1920 h264 30fps + aac, 14.63 s, 5.8 MB.)

## Step 2: full reels (`render_package` + `render_job_status`)
Code: `app/package.py` (validation, image fetching, ElevenLabs TTS, project.json, job runner), tools in `app/server.py`.

| Tool | Inputs | Returns |
|---|---|---|
| `render_package` | `package` (below), `files` (optional; ChatGPT-attached files, listed in `_meta["openai/fileParams"]`) | `job_id` right away (after validation), rows, words, voice_characters, warnings |
| `render_job_status` | `job_id`, `wait_seconds` (0-45, default 20; long-polls) | state `queued/voice/layout/rendering/done/failed`, progress 0-1, and when done a fresh 7-day `download_url`, duration, size |
| `get_sample_package` | none | a ready 3-row Benson package (image URLs valid 1 h) to pass straight to render_package |
| `renderer_status`, `render_benson_row_one` | none | unchanged (status now also shows the voice budget) |

**package**
```
title (≤70), slug?, voice = "daniel" | <ElevenLabs voice_id>, credits? (end-card text, wrapped), end_card_url?, series_line?, post_caption?,
nobreak? [names never split across caption lines/chunks], pronunciations? {"Asael": "Ay-sul"}  (voice only; captions keep spelling),
rows: [ 1-20 × {
   narration      what Daniel says (≤700 chars/row)
   caption?       on-screen text only if it differs (timing then spread proportionally)
   image | quote  main visual: image ref, or {text ≤320, attribution ≤140, heading? ≤40} dark-teal quote card
   motion?        zoom_in (default) | zoom_out | pan_left | pan_right (wide image) | pan_up | pan_down (tall image) | static
   extra_shots?   ≤3 × {at: "phrase from the row's caption", image | quote, motion?}
   audio?         existing-audio override for the row (https URL or file:<name>); skips TTS for that row
}]
```
**Image references** (`image` strings): `https://…` (server downloads it), `file:<file_name>` / `file:<index>` (a file ChatGPT attached in `files`; ChatGPT passes
`{download_url, file_id, mime_type?, file_name?}` per OpenAI's documented `openai/fileParams` mechanism), or a small `data:image/…;base64,…` (≤2 MB).
Limits: JPEG/PNG/WebP, ≤15 MB, ≤80 MP, ≤30 distinct images, 20 s per download, 120 s total; https only, public IPs only (no metadata/private
addresses), ≤3 redirects each re-checked. Images under 600 px on the short side get a "will look soft" warning.

**Validation before any credits are spent:** row count, text lengths, `at` phrases exist in order, exactly one of image/quote per shot,
the voice text (after pronunciation swaps) ≤ **3,000 characters per job**, ≤ **15,000 per day per instance**, every image downloaded and decoded.
Word total outside 230-300 is a warning only. Errors come back as one message listing every problem.

**Look:** same renderer and settings as the Benson fixture (render.py unmodified): 1080×1920/30 fps, Montserrat boxed uppercase captions
(auto-chunked ≤ ~6 words, not ending on "and/the/of", never inside `nobreak` names), IF sunburst logo lower right, linear zoom/pan stills,
0.35 s dissolves, dark-teal quote cards and end card (title, URL, series line, credits), narration mastered to −14 LUFS.
Pans that the image can't support fall back to zoom_in (with a warning). Voice: ElevenLabs Daniel `onwK4e9ZLuTAKqWW03F9`, model `eleven_v4`,
stability 0.65 / similarity 0.7, seed 1803, previous/next-row stitching (same as `tts_elevenlabs.py`); caption timing comes from the character
alignment. One job at a time (shared with render_benson_row_one). Render speed on Cloud Run ≈ 4-5× the video length (≈ 7-9 min for a 110 s reel).

**Example prompt for the ChatGPT agent**
> Make an Interpreting Interpreter reel with the renderer. Title: "<article title>". Use these rows in order (narration — image URL — motion):
> 1. "<sentence>" — https://…/image1.jpg — zoom_in
> 2. "<sentence>" — https://…/image2.png — pan_right; switch to https://…/image3.jpg at "<phrase>"
> 3. "<sentence>" — quote card: "<exact quote>" — <attribution>
> …
> Credits: "Images: …". Pronunciations: {"Asael": "Ay-sul"}. Don't split these names: [...].
> Call render_package, then call render_job_status every minute until it's done, and give me the download link and the duration.

(Quick test: "Call get_sample_package, pass its package to render_package, and poll render_job_status until done." ≈450 voice characters.)

Tests: `tests/package_flow.py` (local: fixture audio override + base64 image, no credits; `BASE=… MCP_TOKEN=… … --tts` live with real Daniel).
Last live run 2026-12-06: 14/14; 3-row sample → 35.6 s MP4, 1080×1920 h264 + AAC 48 kHz, 450 voice characters, ~170 s end to end (`sample_package_live.mp4`).

## Gotchas found
- **New tools not visible in ChatGPT after adding them to the server:** ChatGPT keeps a shared snapshot of the tool list taken at plugin creation (our logs show its only `tools/list` was at plugin creation, 19:35 UTC; later sessions and the 21:03 UTC reconnect never called it). Reconnecting only re-runs OAuth. A workspace admin/owner must open the plugin's settings (Workspace settings → Plugins/Apps → the app → Configure/Tool control) and press **Refresh** for new or changed tools, review/enable them, and (Business) publish the update. See the OpenAI help article 12584461.
- 2 GiB + 4 render workers ran out of memory on a multi-scene render (instance killed, job lost). Now 4 GiB and RENDER_JOBS=2 (same speed on 2 vCPU).
- Jobs live in instance memory/disk: if the instance restarts mid-render, render_job_status says unknown job_id; just resubmit.
- The Cloud Build default service account (compute SA) needed `roles/cloudbuild.builds.builder` and `roles/run.builder` on the project before the first build worked.
- Downloads live on the instance's disk. With concurrency 4 the autoscaler started extra instances during the CPU-heavy render and the download hit one without the file (404); concurrency 80 fixed it. (Fixed properly 2026-12-11: finished output is now also in object storage, see the scale-to-zero note.)
- Scale-to-zero: finished MP4s + meta.json are uploaded to the private bucket `gs://boxwood-veld-512615-p5-renderer-artifacts/jobs/<job_id>/` (`GCS_BUCKET`), so 7-day links keep working after the instance is recycled; `/downloads` serves the local file if present, else streams from GCS, and `render_job_status` can re-issue a link for a finished job after a restart. The bucket has uniform access, public access prevention enforced and lifecycle rules that delete `jobs/` after 8 days and `tts-cache/` after 30 days; the runtime SA has `roles/storage.objectAdmin` on it only. Only running jobs are lost on restart.

## Step 3: staged workflow + review_render (added 2026-12-11, NOT yet deployed)
Code: `app/review.py` (review), `app/script.py` (Video Script parsing, approval table, Commons search), staging in `app/server.py` / `app/package.py`.

Tool order the ChatGPT agent should follow (the server `instructions` say the same):
1. Summary written **without** the on-camera "my voice" Video Script table (interpreter_summary `--no-video-script`).
2. `parse_lay_script(markdown)` → title, post_caption, credits, one row per table row, each row's image cue / named files, and warnings (e.g. the article title page used on any row but the last).
3. Find a different real picture per row: `search_images(query)` (Wikimedia Commons, returns https URLs + licence + credit line) or files the user attaches (Joseph Smith Papers, Church History Library).
4. `stage_package(package, files)` → validates everything (same checks as before + **picture variety**), saves it, spends no credits, voices/renders nothing. Returns `script_for_approval_markdown` and a picture sheet image. The agent shows this to Kyler and waits.
5. `start_render(job_id, script_approved=true)` only after Kyler approves → `render_job_status` until done.
6. `review_render(job_id)` → JSON report + contact sheet + key frames as MCP image content (no download needed).

`render_package` still exists as a one-step call but refuses unless `script_approved=true`.

**Picture variety rule (validate):** with ≥5 image shots, a package is rejected if one picture (perceptual hash, so a resized/re-encoded copy counts as the same) is on >2 shots, or if fewer than 60% of the shots have distinct pictures. `allow_repeated_images=true` downgrades it to a warning. Quote cards are exempt.

**review_render:** runs `renderer/check.py` (1080x1920/h264/30, aac 48k, duration, −14 LUFS/true peak, motion uniformity, captions vs narration, caption ≥1 s, caption layout, logo position, caption/audio sync, letterboxing, end card), plus picture variety, speech pace per row (words/s from the saved TTS data), and a **listen-through**: the MP4's audio is transcribed with ElevenLabs Scribe (`ELEVENLABS_STT_MODEL`, default `scribe_v2`, falls back to `scribe_v1`) and compared word-by-word with the text the voice was given (numbers spoken, respelled names ignored; fails above 8% differing words).
Needs the **`speech_to_text` permission on the ElevenLabs API key**; the current key lacks it (checked 2026-12-11: HTTP 401 missing_permissions), so on the server the listen-through is reported as `skipped` with that reason and nothing else fails. To turn it on: ElevenLabs dashboard → API keys → the key → enable Speech to Text (a new secret version is not needed if you edit the existing key's permissions). Cost ≈ one minute of Scribe audio per review.
First call starts the review in a background thread (≈ 10-60 s) and returns `state: running`; call again (long-polls up to 45 s). The result is saved in `<job>/review/review.json`, so repeats are free (`force=true` reruns). Jobs and reviews live in instance memory/disk exactly like renders (about an hour).

Tests: `.venv/bin/python -m pytest tests/test_review.py -q` (offline, 7 tests), `.venv/bin/python tests/review_flow.py` (local MCP end to end, 21 checks, no credits), `tests/package_flow.py` (now passes `script_approved`).
Redeploy command is unchanged (above). After deploying, hit **Refresh tools** on the plugin in ChatGPT (it caches the tool list) and update the agent instructions (see [docs/chatgpt-workflow.md](../docs/chatgpt-workflow.md)).
