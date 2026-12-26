"""Thin MCP server (streamable HTTP at /mcp) in front of the fixed Benson row-one render."""
import asyncio, json, logging, os, shutil, threading, time
from urllib.parse import urlencode
from typing import Any
import uvicorn
from mcp.server.fastmcp import FastMCP, Image as McpImage
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.concurrency import iterate_in_threadpool
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse

from .config import Config
from . import drafting as DS
from .draft_jobs import DraftJobs, normalize_id
from . import draft_pdf as DP
from . import renderer as R
from . import package as P
from . import review as RV
from . import script as S
from .oauth import OAuthServer
from .storage import ArtifactStore
from .security import AuthMiddleware, sign, signed_url, signing_secret, verify_signed

log = logging.getLogger("renderer-mcp")


# Cloud Run rejects any HTTP/1 response that carries a Content-Length above 32 MiB ("Response size was too large",
# client sees a 500). Larger bodies must go out without Content-Length so they are sent with chunked transfer encoding.
CLOUD_RUN_MAX_CONTENT_LENGTH = 32 * 1024 * 1024


def _parse_range(value: str | None, size: int):
    """Single byte range -> (start, end) inclusive; None if absent/unsupported (send whole file); 'unsatisfiable' -> 416."""
    if not value or not value.startswith("bytes=") or "," in value:
        return None
    spec = value[6:].strip()
    if "-" not in spec:
        return None
    a, b = (x.strip() for x in spec.split("-", 1))
    try:
        if a == "":
            n = int(b)
            if n <= 0 or size == 0:
                return "unsatisfiable"
            return max(size - n, 0), size - 1
        start = int(a); end = int(b) if b else size - 1
    except ValueError:
        return None
    if start >= size:
        return "unsatisfiable"
    if end < start:
        return None
    return start, min(end, size - 1)


def _video_response(request: Request, size: int, reader, dl_name: str, hdrs: dict) -> Response:
    """Serve an MP4 (local file or GCS blob) with HEAD and single Range support, never declaring a Content-Length
    above Cloud Run's 32 MiB limit."""
    h = {**hdrs, "Accept-Ranges": "bytes", "Content-Disposition": f'attachment; filename="{dl_name}"'}
    head = request.method.upper() == "HEAD"
    rng = None if head else _parse_range(request.headers.get("range"), size)
    if rng == "unsatisfiable":
        return Response(status_code=416, headers={**h, "Content-Range": f"bytes */{size}", "Content-Length": "0"})
    status = 200
    start, length = 0, size
    if rng is not None:
        start, end = rng; length = end - start + 1; status = 206
        h["Content-Range"] = f"bytes {start}-{end}/{size}"
    if head or length <= CLOUD_RUN_MAX_CONTENT_LENGTH:  # HEAD has no body, so declaring the length is always safe
        h["Content-Length"] = str(length)
    if head or length == 0:
        return Response(status_code=status, media_type="video/mp4", headers=h)
    return StreamingResponse(iterate_in_threadpool(reader(start, length)), status_code=status, media_type="video/mp4", headers=h)


def build_app(cfg: Config):
    secret = signing_secret(cfg)
    hosts = {cfg.public_host, "localhost:*", "127.0.0.1:*", *[h.strip() for h in cfg.extra_hosts.split(",") if h.strip()]}
    origin = cfg.public_base_url
    mcp = FastMCP(
        "benson-reel-renderer", stateless_http=True, json_response=True, port=cfg.port, host="0.0.0.0",
        instructions=("Renders Interpreting Interpreter vertical reels (1080x1920, Montserrat boxed captions, IF logo, Daniel voiceover). "
                      "Workflow in order: (1) the summary and the Video Script (formerly called the Lay Academic script) are written WITHOUT the on-camera 'my voice' table; "
                      "(2) parse_lay_script turns the Video Script into package rows and lists the image cues; (3) find a different real picture for every row "
                      "(search_images or attached files; the article title page is only for the last row); (4) stage_package validates everything and returns the "
                      "script table + picture sheet WITHOUT voicing or rendering anything; hand that table to the user and wait for their approval; "
                      "(5) only then start_render, poll render_job_status; (6) review_render to check the finished video. "
                      "For API-backed script drafting, use draft_script_pdf for the original article PDF, or draft_script for verified printed-page text, only after user approval (Gemini 4 Neon), with a new random UUIDv4 request_id; poll draft_job_status using that ID. Never repeat a paid call after a timeout. "
                      "get_sample_package returns a ready 3-row test package. Tools take no file paths or shell input."),
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=sorted(hosts),
                                                     allowed_origins=[origin, "https://chatgpt.com", "https://chat.openai.com"]),
    )
    store = ArtifactStore(cfg)
    jobs = P.Jobs(cfg, store)
    drafting = DS.DraftConfig.from_env()
    draft_jobs = DraftJobs(cfg, store, drafting, secret)
    if store.enabled: threading.Thread(target=store.selfcheck, daemon=True).start()

    @mcp.tool(title="Renderer status", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    def renderer_status() -> dict[str, Any]:
        """Report ffmpeg version, renderer version, and whether the saved Benson fixture is present. Read-only."""
        fx = R.fixture_report(cfg); ff = R.ffmpeg_version()
        return dict(ok=bool(ff and fx["present"] and R.renderer_version(cfg)), ffmpeg_version=ff, renderer_version=R.renderer_version(cfg),
                    fixture_present=fx["present"], fixture=fx, render_busy=jobs.busy is not None,
                    download_link_ttl_seconds=cfg.download_ttl, elevenlabs_key_configured=cfg.elevenlabs_key_set,
                    tts_char_cap_per_job=jobs.max_chars, tts_chars_today=jobs.chars_today, tts_char_cap_per_day=jobs.max_day,
                    script_drafting={**drafting.public_status(), "execution": "background_job",
                                      "durable_results": store.enabled, "max_source_pages": DS.MAX_SOURCE_PAGES,
                                      "max_source_chars": DS.MAX_SOURCE_CHARS, "max_source_page_chars": DS.MAX_SOURCE_PAGE_CHARS,
                                      "pdf_max_bytes": DP.MAX_PDF_BYTES, "job_unknown_after_seconds": DS.PROVIDER_TIMEOUT_SECONDS + 120})

    @mcp.tool(title="Draft a review-only Interpreter script", annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
    async def draft_script(request: DS.DraftInput, request_id: str) -> dict[str, Any]:
        """Start a background Gemini 4 Neon ten-row draft. Ask for explicit approval to transmit the article text and any voice
        sample to Google for one potentially billable call; only then set source_approved=true. Generate and remember a random
        UUIDv4 request_id before invoking. Returns immediately with a job_id (the same ID). Poll draft_job_status every 20–30
        seconds (each read may wait up to 45 seconds). If the start response is lost, poll the original request_id; do not submit a new one without approval.
        Does not find pictures, stage, narrate, render, publish, or give approval."""
        return await asyncio.to_thread(draft_jobs.start, request, request_id)

    @mcp.tool(title="Start a draft from the original PDF", meta={"openai/fileParams": ["files"],
              "openai/toolInvocation/invoking": "Extracting the article…", "openai/toolInvocation/invoked": "Article draft queued"},
              annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
    async def draft_script_pdf(request: DS.PdfDraftInput, request_id: str, files: list[P.FileRef] | None = None) -> dict[str, Any]:
        """Use for long text PDFs. Attach exactly one original article PDF (up to 150 pages, 50 MiB), and give the verified
        consecutive printed first/last page numbers; the PDF must be the complete article, not a volume or scan with missing text.
        First ask the user to approve sending the extracted full text (not the PDF) and any voice sample to Google for one
        potentially billable Neon draft. Set source_approved=true only after approval. Generate a random UUIDv4 request_id before
        the call. Extracts every page, rejects missing text or mismatched pagination without billing, and queues the same background
        draft job; poll draft_job_status with the original UUID even if the initial response is lost. No audio, render, or publishing."""
        if not request.source_approved:
            raise DS.DraftError("Ask the user to approve sending the extracted text to Gemini for this paid draft.")
        normalize_id(request_id)
        if drafting.readiness() != "ready":
            raise DS.DraftError(f"Script drafting is not ready ({drafting.readiness()}); no provider request was made.")
        spec = await asyncio.to_thread(DP.prepare_pdf, cfg, request, files)
        return await asyncio.to_thread(draft_jobs.start, spec, request_id)

    @mcp.tool(title="Read a private draft job status", annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def draft_job_status(job_id: str, wait_seconds: int = 30) -> dict[str, Any]:
        """Read status by the original UUIDv4. No provider call is made. Waits up to wait_seconds (0–45) for a running job.
        When done, result contains validated script, actual model, usage, image cues and editorial checks. Verify claims and show
        the script for approval. A draft can take up to 30 minutes; keep polling the same ID while running, or resume polling later.
        Failed/unknown/expired jobs do not resume automatically; investigate possible charges before a new request. Never render automatically."""
        end = time.monotonic() + max(0, min(int(wait_seconds), 45))
        while True:
            status = await asyncio.to_thread(draft_jobs.status, job_id)
            if status.get("state") != "running" or time.monotonic() + 5 > end:
                return status
            await asyncio.sleep(5)

    @mcp.tool(title="Render Benson row one", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def render_benson_row_one() -> dict[str, Any]:
        """Render row one (the opening ~12 s plus end card) of the saved Benson reel with the saved voiceover, using the fixed renderer
        command in a fresh isolated job folder. Takes no arguments. Returns a private, time-limited MP4 download URL and the video's
        duration and resolution. Only one render runs at a time."""
        if not jobs.acquire("row-one"):
            raise RuntimeError("A render is already running; try again in a minute.")
        try:
            info = await asyncio.to_thread(R.render_row_one, cfg, store)
        finally:
            jobs.release()
        url, exp = signed_url(cfg, secret, info["job_id"])
        return dict(download_url=url, expires_at_unix=exp, expires_in_seconds=cfg.download_ttl, file_name=f"benson_row1_{info['job_id'][:8]}.mp4",
                    **{k: info[k] for k in ("job_id", "duration_seconds", "width", "height", "video_codec", "audio_codec", "fps", "size_bytes", "render_seconds", "row", "audio")})

    _file_schema = {"type": "object", "properties": {"download_url": {"type": "string"}, "file_id": {"type": "string"},
                    "mime_type": {"type": "string"}, "file_name": {"type": "string"}}, "required": ["download_url", "file_id"]}

    _closed = dict(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    def _remember_stage(v: dict) -> dict:
        meta = v["meta"]; staged = [(j, d) for j, d in jobs.jobs.items() if d["state"] == "staged"]
        for j, d in sorted(staged, key=lambda x: x[1]["created"])[:max(0, len(staged) - 4)]:
            shutil.rmtree(d["v"]["job"], ignore_errors=True); jobs.jobs.pop(j, None)
        jobs.jobs[meta["job_id"]] = dict(state="staged", progress=0.0, created=time.time(), meta=meta, rows_voiced=0, tts_chars_used=0, v=v)
        return v

    async def _stage(package: P.Package, files: list[P.FileRef] | None) -> dict:
        try:
            v = await asyncio.to_thread(P.validate, cfg, jobs, package, files or [])
        except P.PackageError as e:
            raise ValueError("Package not accepted: " + str(e))
        return _remember_stage(v)

    def _start(job_id: str, key: str) -> dict:
        st = jobs.jobs.get(job_id)
        if not st or st["state"] != "staged":
            raise ValueError("Unknown or already-started job_id: call stage_package again (staged packages are kept about an hour and are lost if the server restarted).")
        v = st["v"]; meta = v["meta"]
        if not v["job"].exists(): jobs.jobs.pop(job_id, None); raise ValueError("The staged package expired; call stage_package again.")
        # No key / budget checks here: rows whose narration is already cached need neither. run_job checks both per row,
        # only when a row actually has to be synthesized.
        if not jobs.acquire("package"):
            raise RuntimeError("Another render is running; wait for it to finish (render_job_status) and try again.")
        try:
            st.update(state="queued", created=time.time())
            threading.Thread(target=P.run_job, args=(cfg, jobs, v, "" if v.get("visual_reuse") else key), daemon=True).start()
        except P.PackageError as e:
            jobs.release(); raise ValueError("Package not accepted: " + str(e))
        except Exception:
            jobs.release(); raise
        return dict(job_id=job_id, state="queued", title=meta["title"], rows=meta["rows"], words=meta["words"], voice_characters=meta["tts_chars"],
                    warnings=meta["warnings"], next_step="Call render_job_status with this job_id every 30-60 seconds until state is 'done' (usually 3-8 minutes).")

    @mcp.tool(title="Parse a Video Script", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    def parse_lay_script(markdown: str) -> dict[str, Any]:
        """Step 2. Paste the full Video Script (title line, script table, Post Caption, Image Sources). Older scripts titled 'Lay Academic Script' work too. Returns the title, post_caption, credits and
        one package row per table row (narration, caption only when it differs), plus each row's image cue and any `image_files` named in it. Optional Image Notes and the Image Sources section
        are retained for the script/description, not rendered. Nothing is
        rendered or voiced. Image cues are NOT pictures: you must find a real, different picture for every row (search_images, or files the user attached)
        and put it in rows[].image. The warnings flag the article title page used on any row except the last."""
        if len(markdown) > 60000: raise ValueError("script too long")
        out = S.parse_lay_script(markdown)
        if not out["rows"]: raise ValueError("No Video Script table found. Expected | # | Narration (spoken) | On-screen caption | Image | rows.")
        return out

    @mcp.tool(title="Search public-domain images", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True))
    async def search_images(query: str, limit: int = 8) -> dict[str, Any]:
        """Search Wikimedia Commons for a picture to use on a row. Returns https `image_url`s (at most 1600 px wide, usable directly as rows[].image),
        size, licence and a ready-made credit line to add to package.credits. Use specific queries ('Camp meeting 1829 painting', 'Thomas Paine portrait').
        Joseph Smith Papers / Church History Library images are not searchable here: ask the user to attach those files."""
        q = " ".join(query.split())[:120]
        if not q: raise ValueError("query is empty")
        try: res = await asyncio.to_thread(S.search_commons, q, max(1, min(int(limit or 8), 15)))
        except Exception as e: raise RuntimeError(f"Wikimedia Commons search failed ({type(e).__name__}); try again or attach a file instead")
        return dict(query=q, results=res, note="Check the picture really matches the narration; add each credit line to package.credits (max ~320 characters in total).")

    _pkg_hint = ("`package.rows` are the script rows in order; each row has `narration` (what Daniel says), an `image` (https URL, 'file:<file_name>' / 'file:<index>' "
                 "for an image attached in `files`, or a small data: URI) or a `quote` card, an optional `motion`, optional `extra_shots` that start at a phrase of the row, "
                 "and optional `caption` if the on-screen text differs. Put image identification and caveats in `image_note` on the row or shot; "
                 "it appears in the approval script only, not in the video. Use a different picture on almost every shot: a package that repeats one picture (such as the article "
                 "title page) on most shots is rejected.")

    @mcp.tool(title="Stage a reel package for approval", meta={"openai/fileParams": ["files"], "openai/toolInvocation/invoking": "Checking the package…",
              "openai/toolInvocation/invoked": "Package staged"}, structured_output=False,
              description=("Step 4. Validates the whole package (text limits, voice budget, every image downloaded and decoded, picture variety) and saves it, but does NOT voice "
                           "or render anything and spends no ElevenLabs credits. " + _pkg_hint + " Returns a job_id, the script table (narration, caption, picture per shot) and a "
                           "picture sheet. SHOW THE TABLE TO THE USER and wait for their approval (and any edits: stage again) before calling start_render."),
              annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
    async def stage_package(package: P.Package, files: list[P.FileRef] | None = None) -> list:
        v = await _stage(package, files); meta = v["meta"]
        info = dict(job_id=meta["job_id"], state="staged", title=meta["title"], rows=meta["rows"], words=meta["words"], voice_characters=meta["tts_chars"],
                    warnings=meta["warnings"], image_variety=meta["image_variety"],
                    script_for_approval_markdown=S.handout_markdown(meta, v["rows"], v["refs"]),
                    next_step="Show script_for_approval_markdown (and the picture sheet) to the user and ask for approval. Only after they approve, call start_render with this job_id and script_approved=true.")
        sheet = await asyncio.to_thread(S.image_sheet, v["job"], v["rows"], v["refs"])
        return [json.dumps(info, ensure_ascii=False), McpImage(data=sheet, format="jpeg")]

    if cfg.visual_reuse_enabled:
        @mcp.tool(title="Stage a visual-only rerender",
                  meta={"openai/fileParams": ["files"]}, structured_output=False,
                  annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
        async def stage_visual_revision(revision: P.VisualRevision, files: list[P.FileRef] | None = None) -> list:
            """Provide a completed job ID from this renderer environment and one revised visual row per original narration row.
            Ordinary image, quote, motion and phrase-cued extra shots are supported; no custom animations.
            Put image notes in `image_note` on the row or shot for the approval script only.
            Existing script, mastered audio and exact caption timing are locked. A legacy job without the private reuse archive
            cannot be rerendered this way; no automatic fallback, voice generation or charges. Show the picture sheet to the user;
            once approved, call start_render with the staged job ID and script_approved=true."""
            v = await asyncio.to_thread(P.stage_visual_revision, cfg, jobs, revision, files or [])
            meta = v["meta"]
            try:
                sheet = await asyncio.to_thread(S.image_sheet, v["job"], v["rows"], v["refs"])
                handout = S.handout_markdown(meta, v["rows"], v["refs"])
            except Exception:
                shutil.rmtree(v["job"], ignore_errors=True)
                raise
            _remember_stage(v)
            info = dict(job_id=meta["job_id"], state="staged", source_job_id=revision.source_job_id,
                        rows=meta["rows"], voice_characters=0, warnings=meta["warnings"],
                        script_for_approval_markdown=handout,
                        next_step="Show the picture sheet for approval; then call start_render for this staged visual revision.")
            return [json.dumps(info, ensure_ascii=False), McpImage(data=sheet, format="jpeg")]

    @mcp.tool(title="Start rendering a staged package", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
    async def start_render(job_id: str, script_approved: bool = False) -> dict[str, Any]:
        """Step 5. Voices (ElevenLabs Daniel) and renders a package saved by stage_package. Set script_approved=true ONLY after the user has seen the script table
        from stage_package and approved it in this conversation; otherwise it refuses. Returns immediately; poll render_job_status every 30-60 s. One job runs at a time."""
        if not script_approved:
            raise ValueError("Not started: show the user the script table from stage_package and get their approval first, then call start_render with script_approved=true.")
        if not R.JOB_ID_RE.match(job_id or ""): raise ValueError("bad job_id")
        return _start(job_id, os.environ.get("ELEVENLABS_API_KEY", ""))

    @mcp.tool(title="Render a reel package (one step)", meta={"openai/fileParams": ["files"], "openai/toolInvocation/invoking": "Checking the package…",
              "openai/toolInvocation/invoked": "Render started"},
              description=("Stage and start in one call. Prefer stage_package + start_render. Refuses unless script_approved=true, which you may set only when the user has already "
                           "seen and approved this exact script table. " + _pkg_hint + " Returns a job_id; poll render_job_status every 30-60 s until 'done'."),
              annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
    async def render_package(package: P.Package, files: list[P.FileRef] | None = None, script_approved: bool = False) -> dict[str, Any]:
        if not script_approved:
            raise ValueError("Not started: call stage_package first, show the user the script table, and only after they approve call start_render (or pass script_approved=true here).")
        key = os.environ.get("ELEVENLABS_API_KEY", "")
        if any(not r.audio for r in package.rows) and not key: raise RuntimeError("The server has no ElevenLabs key configured.")
        v = await _stage(package, files)
        try: return _start(v["meta"]["job_id"], key)
        except Exception:
            shutil.rmtree(v["job"], ignore_errors=True); jobs.jobs.pop(v["meta"]["job_id"], None); raise

    reviews = RV.Reviews(cfg)

    @mcp.tool(title="Review a finished render", structured_output=False,
              annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True))
    async def review_render(job_id: str, wait_seconds: int = 40, max_frames: int = 6, force: bool = False) -> list:
        """Step 6. Look-through and listen-through of a finished render, over MCP (no download needed). Runs layout, loudness, caption/audio sync, logo, end-card and
        picture-variety checks, checks the speech pace, and transcribes the audio and compares it with the script the voice was given (when the ElevenLabs key allows
        speech-to-text). Returns a JSON report plus a contact sheet and key frames as images. First call starts the review (about 30-90 s): if it says state 'running',
        call again. Report the failed checks and the listen-through differences to the user; pronunciation taste and picture relevance still need their own look."""
        if not R.JOB_ID_RE.match(job_id or ""): raise ValueError("bad job_id")
        st = jobs.jobs.get(job_id)
        if st and st["state"] not in ("done",): raise ValueError(f"That job is {st['state']}; review it after render_job_status says 'done'.")
        if not (cfg.jobs_dir / job_id / "meta.json").exists(): raise ValueError("Unknown job_id or the render is gone (jobs are kept about an hour and are lost if the server restarted).")
        rv = reviews.start(job_id, os.environ.get("ELEVENLABS_API_KEY", ""), force=bool(force))
        end = time.time() + max(0, min(int(wait_seconds or 0), 45))
        while rv["state"] == "running" and time.time() < end: await asyncio.sleep(1)
        if rv["state"] == "running": return [json.dumps(dict(job_id=job_id, state="running", elapsed_seconds=round(time.time() - rv["started"]), next_step="Call review_render again in 20-30 seconds."))]
        if rv["state"] == "failed": raise RuntimeError("review failed: " + rv.get("error", "unknown"))
        res = rv["result"]
        frames = await asyncio.to_thread(RV.images_for_reply, cfg, job_id, max(0, min(int(max_frames), 24)))
        out: list = [json.dumps(dict(state="done", **{k: v for k, v in res.items() if k not in ("frames",)}, images_attached=[f[0] for f in frames]), ensure_ascii=False)]
        out += [McpImage(data=b, format="jpeg") for _, b in frames]
        return out

    @mcp.tool(title="Render job status", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def render_job_status(job_id: str, wait_seconds: int = 20) -> dict[str, Any]:
        """Progress of a render job (from start_render or render_package). Waits up to `wait_seconds` (0-45) for it to finish. When state is 'done' the result has a
        fresh private download_url (valid for the configured link lifetime, 7 days by default; call again for a new one), duration, rows and word count. state 'failed' has the error."""
        st = jobs.jobs.get(job_id)
        if not st and R.JOB_ID_RE.match(job_id or "") and store.enabled:  # server restarted: finished jobs are still in GCS
            gm = await asyncio.to_thread(store.get_meta, job_id)
            if gm and gm.get("file"):
                url, _ = signed_url(cfg, secret, job_id)
                return dict(job_id=job_id, state="done", progress=1.0, title=gm.get("title"), rows=gm.get("rows"), words=gm.get("words"),
                            warnings=gm.get("warnings", []), download_url=url, expires_in_seconds=cfg.download_ttl, file_name=gm["file"],
                            duration_seconds=gm.get("duration_seconds"), width=gm.get("width"), height=gm.get("height"),
                            size_bytes=gm.get("size_bytes"), audio_codec=gm.get("audio_codec"),
                            voice_characters_used=gm.get("tts_chars_used"), tts_cache_hits=gm.get("tts_cache_hits"),
                            tts_cache_misses=gm.get("tts_cache_misses"),
                            visual_reuse_available=gm.get("visual_reuse_available", False),
                            visual_source_job_id=gm.get("visual_source_job_id"), visual_shots=gm.get("visual_shots"))
        if not st:
            raise ValueError("Unknown job_id (running jobs are lost if the server restarted; finished renders are kept for 8 days when cloud storage is configured, otherwise about an hour).")
        end = time.time() + max(0, min(int(wait_seconds or 0), 45))
        while st["state"] not in ("done", "failed") and time.time() < end:
            await asyncio.sleep(1)
        m = st["meta"]
        out = dict(job_id=job_id, state=st["state"], progress=st["progress"], title=m["title"], rows=m["rows"], words=m["words"],
                   rows_voiced=st.get("rows_voiced", 0), voice_characters_used=st.get("tts_chars_used", 0),
                   tts_cache_hits=st.get("tts_cache_hits", 0), tts_cache_misses=st.get("tts_cache_misses", 0), warnings=m["warnings"],
                   elapsed_seconds=round((st.get("finished") or time.time()) - st["created"], 1))
        if st["state"] == "done":
            url, exp = signed_url(cfg, secret, job_id); r = st["result"]
            out.update(download_url=url, expires_in_seconds=cfg.download_ttl, file_name=m["file"], duration_seconds=r["duration_seconds"],
                       width=r["width"], height=r["height"], size_bytes=r["size_bytes"], audio_codec=r["audio_codec"],
                       visual_reuse_available=m.get("visual_reuse_available", False),
                       visual_source_job_id=m.get("visual_source_job_id"), visual_shots=m.get("visual_shots"))
        elif st["state"] == "failed":
            out["error"] = st.get("error")
        else:
            out["next_step"] = ("Staged only, nothing is voiced or rendered yet: get the user's approval of the script table, then call start_render."
                                if st["state"] == "staged" else "Still working; call render_job_status again in 30-60 seconds.")
        return out

    sample_imgs = sorted(p.name for p in (cfg.fixture_dir / "images").glob("*") if p.suffix.lower() in (".jpg", ".png"))

    def sample_url(name: str) -> str:
        idx = sample_imgs.index(name); exp = int(time.time()) + 3600; jid = f"sample-{idx}"
        return f"{cfg.public_base_url}/samples/{idx}?" + urlencode({"exp": exp, "sig": sign(secret, jid, exp)})

    @mcp.tool(title="Get sample package", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    def get_sample_package() -> dict[str, Any]:
        """A ready-made 3-row test package (opening of the Benson reel) with image URLs valid for one hour. Pass `package` unchanged to
        render_package to test the whole pipeline (uses about 450 ElevenLabs characters)."""
        script = json.load(open(cfg.fixture_dir / "script.json", encoding="utf-8"))
        n = lambda i: " ".join(script[i])
        pkg = {"title": "A Skeptic among Visionaries", "slug": "benson-sample-3row",
               "rows": [
                   {"narration": n(0), "image": sample_url("01 - Age of Reason 1794 Title Page.png"), "motion": "zoom_in",
                    "extra_shots": [{"at": "and angrily", "image": sample_url("01 - Lucy Mack Smith History 1844-45 Paine Line.jpg")}]},
                   {"narration": n(1), "image": sample_url("02 - Article Title Page.png"), "motion": "zoom_out",
                    "extra_shots": [{"at": "shaped", "image": sample_url("04 - Orrery Lecture Wright of Derby.jpg"), "motion": "pan_right"}]},
                   {"narration": n(2), "image": sample_url("03 - Thomas Paine Portrait.jpg"),
                    "extra_shots": [{"at": "in Common Sense", "image": sample_url("03 - Common Sense Title Page.jpg")},
                                    {"at": "he rejected", "quote": {"text": "Of all the systems of religion that ever were invented, there is none more derogatory to the Almighty …",
                                                                    "attribution": "Thomas Paine, The Age of Reason", "heading": "The Age of Reason"}}]}],
               "voice": "daniel",
               "credits": "Images: Joseph Smith Papers; Church History Library; Laurent Dabos; Joseph Wright of Derby; Interpreter Foundation article.",
               "nobreak": ["Thomas Paine’s", "The Age of Reason", "Common Sense", "Joseph Smith’s", "Joseph Smith", "Asael Smith", "RoseAnn Benson"],
               "pronunciations": {"Asael": "Ay-sul", "1803": "eighteen oh three", "1776": "seventeen seventy-six"}}
        return {"package": pkg, "note": "Image links expire in one hour. Rendering this uses about 450 ElevenLabs characters."}

    @mcp.custom_route("/samples/{idx}", methods=["GET"])
    async def sample_file(request: Request) -> Response:
        idx = request.path_params["idx"]; q = request.query_params
        if not idx.isdigit() or int(idx) >= len(sample_imgs) or not verify_signed(secret, f"sample-{idx}", q.get("exp", ""), q.get("sig", "")):
            return JSONResponse({"error": "invalid or expired link"}, status_code=403)
        f = cfg.fixture_dir / "images" / sample_imgs[int(idx)]
        return FileResponse(f, media_type="image/png" if f.suffix.lower() == ".png" else "image/jpeg", headers={"Cache-Control": "private, no-store"})

    # Advertise one self-contained schema (no $refs) and the ChatGPT file-object shape for `files`.
    def _simplify(x):
        """Drop pydantic noise: titles, `default: null`, and anyOf [X, {type: null}] -> X (optional fields stay out of `required`)."""
        if isinstance(x, dict):
            x = {k: _simplify(v) for k, v in x.items() if k != "title" or isinstance(v, dict)}
            if isinstance(x.get("anyOf"), list):
                rest = [a for a in x["anyOf"] if a != {"type": "null"}]
                if len(rest) == 1 and len(rest) < len(x["anyOf"]):
                    x = {**{k: v for k, v in x.items() if k != "anyOf"}, **rest[0]}
            if x.get("default", 0) is None: x.pop("default")
            return x
        if isinstance(x, list): return [_simplify(v) for v in x]
        return x

    def _inline(schema):
        defs = schema.get("$defs", {})
        def walk(x):
            if isinstance(x, dict):
                if "$ref" in x: return walk(dict(defs[x["$ref"].split("/")[-1]], **{k: v for k, v in x.items() if k != "$ref"}))
                return {k: walk(v) for k, v in x.items() if k != "$defs"}
            if isinstance(x, list): return [walk(v) for v in x]
            return x
        return walk(schema)
    for tool_name in ("render_package", "stage_package", "draft_script", "draft_script_pdf") + (("stage_visual_revision",) if cfg.visual_reuse_enabled else ()):
        t = mcp._tool_manager.get_tool(tool_name)
        sch = _simplify(_inline(t.parameters))
        if tool_name != "draft_script":
            attachments = "Images" if tool_name == "stage_visual_revision" else "Images (or override audio)"
            description = ("Exactly one original article PDF attached in ChatGPT." if tool_name == "draft_script_pdf"
                           else f"{attachments} attached in ChatGPT. Refer to them from rows as 'file:<file_name>' or 'file:<index>'.")
            sch["properties"]["files"] = {"type": "array", "items": _file_schema, "description": description}
            if tool_name == "draft_script_pdf":
                sch["properties"]["files"].update(minItems=1, maxItems=1)
                sch.setdefault("required", []).append("files")
        t.parameters = sch

    async def healthz(_: Request) -> Response:
        return JSONResponse({"ok": True})
    # Cloud Run's front end reserves /healthz on *.run.app (returns its own 404), so also serve /health.
    mcp.custom_route("/healthz", methods=["GET"])(healthz)
    mcp.custom_route("/health", methods=["GET"])(healthz)

    @mcp.custom_route("/downloads/{job_id}", methods=["GET", "HEAD"])
    async def download(request: Request) -> Response:
        job_id = request.path_params["job_id"]; q = request.query_params
        if not R.JOB_ID_RE.match(job_id) or not verify_signed(secret, job_id, q.get("exp", ""), q.get("sig", "")):
            return JSONResponse({"error": "invalid or expired link"}, status_code=403)
        jd = cfg.jobs_dir / job_id; name = f"{R.OUTPUT_NAME}.mp4"; dl_name = f"benson_row1_{job_id[:8]}.mp4"
        hdrs = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        meta = None
        try:
            meta = json.loads((jd / "meta.json").read_text())
        except Exception:
            pass
        if meta is None and store.enabled:  # local job folder is gone (scale-to-zero, restart, retention): ask GCS
            meta = await asyncio.to_thread(store.get_meta, job_id)
        if meta:
            name = meta.get("file") or name; dl_name = meta.get("file") or dl_name
        if "/" in name or "\\" in name:
            return JSONResponse({"error": "not found"}, status_code=404)
        f = jd / name
        if f.is_file():
            size = f.stat().st_size
            return _video_response(request, size, lambda a, n: ArtifactStore.iter_file(f, a, n), dl_name, hdrs)
        if store.enabled:
            found = await asyncio.to_thread(store.open_blob, job_id, name)
            if found:
                blob, size = found
                if size is None:
                    size = await asyncio.to_thread(lambda: len(blob.download_as_bytes()))
                return _video_response(request, int(size), lambda a, n: store.iter_blob(blob, a, n), dl_name, hdrs)
        return JSONResponse({"error": "not found"}, status_code=404)

    oauth = None
    if cfg.builtin_oauth:
        oauth = OAuthServer(cfg); oauth.mount(mcp)
    elif cfg.oauth_enabled:
        async def prm(_: Request) -> Response:
            return JSONResponse({"resource": cfg.public_base_url, "authorization_servers": [cfg.oauth_auth_server],
                                 "scopes_supported": [cfg.oauth_scope] if cfg.oauth_scope else [], "bearer_methods_supported": ["header"]})
        mcp.custom_route("/.well-known/oauth-protected-resource", methods=["GET"])(prm)
        mcp.custom_route("/.well-known/oauth-protected-resource/mcp", methods=["GET"])(prm)

    return AuthMiddleware(mcp.streamable_http_app(), cfg, oauth)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = Config(); cfg.validate()
    log.info("starting on :%s, public base %s, auth=%s", cfg.port, cfg.public_base_url,
             ("bearer+builtin-oauth" if cfg.builtin_oauth else "bearer") if cfg.auth_token else ("oauth" if cfg.oauth_enabled else "NONE (local test)"))
    uvicorn.run(build_app(cfg), host="0.0.0.0", port=cfg.port, log_level="info", proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
