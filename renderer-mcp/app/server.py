"""Thin MCP server (streamable HTTP at /mcp) in front of the fixed Benson row-one render."""
import asyncio, json, logging, threading, time
from urllib.parse import urlencode
from typing import Any
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from .config import Config
from . import renderer as R
from . import package as P
from .oauth import OAuthServer
from .security import AuthMiddleware, sign, signed_url, signing_secret, verify_signed

log = logging.getLogger("renderer-mcp")


def build_app(cfg: Config):
    secret = signing_secret(cfg)
    hosts = {cfg.public_host, "localhost:*", "127.0.0.1:*", *[h.strip() for h in cfg.extra_hosts.split(",") if h.strip()]}
    origin = cfg.public_base_url
    mcp = FastMCP(
        "benson-reel-renderer", stateless_http=True, json_response=True, port=cfg.port, host="0.0.0.0",
        instructions=("Renders Interpreting Interpreter vertical reels (1080x1920, Montserrat boxed captions, IF logo, Daniel voiceover). "
                      "Use render_package to start a reel from rows of narration + images, then poll render_job_status until done. "
                      "get_sample_package returns a ready 3-row test package. Tools take no file paths or shell input."),
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=sorted(hosts),
                                                     allowed_origins=[origin, "https://chatgpt.com", "https://chat.openai.com"]),
    )
    jobs = P.Jobs(cfg)

    @mcp.tool(title="Renderer status", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    def renderer_status() -> dict[str, Any]:
        """Report ffmpeg version, renderer version, and whether the saved Benson fixture is present. Read-only."""
        fx = R.fixture_report(cfg); ff = R.ffmpeg_version()
        return dict(ok=bool(ff and fx["present"] and R.renderer_version(cfg)), ffmpeg_version=ff, renderer_version=R.renderer_version(cfg),
                    fixture_present=fx["present"], fixture=fx, render_busy=jobs.busy is not None,
                    download_link_ttl_seconds=cfg.download_ttl, elevenlabs_key_configured=cfg.elevenlabs_key_set,
                    tts_char_cap_per_job=jobs.max_chars, tts_chars_today=jobs.chars_today, tts_char_cap_per_day=jobs.max_day)

    @mcp.tool(title="Render Benson row one", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def render_benson_row_one() -> dict[str, Any]:
        """Render row one (the opening ~12 s plus end card) of the saved Benson reel with the saved voiceover, using the fixed renderer
        command in a fresh isolated job folder. Takes no arguments. Returns a private, time-limited MP4 download URL and the video's
        duration and resolution. Only one render runs at a time."""
        if not jobs.acquire("row-one"):
            raise RuntimeError("A render is already running; try again in a minute.")
        try:
            info = await asyncio.to_thread(R.render_row_one, cfg)
        finally:
            jobs.release()
        url, exp = signed_url(cfg, secret, info["job_id"])
        return dict(download_url=url, expires_at_unix=exp, expires_in_seconds=cfg.download_ttl, file_name=f"benson_row1_{info['job_id'][:8]}.mp4",
                    **{k: info[k] for k in ("job_id", "duration_seconds", "width", "height", "video_codec", "audio_codec", "fps", "size_bytes", "render_seconds", "row", "audio")})

    _file_schema = {"type": "object", "properties": {"download_url": {"type": "string"}, "file_id": {"type": "string"},
                    "mime_type": {"type": "string"}, "file_name": {"type": "string"}}, "required": ["download_url", "file_id"]}

    @mcp.tool(title="Render a reel package", meta={"openai/fileParams": ["files"], "openai/toolInvocation/invoking": "Checking the package…",
              "openai/toolInvocation/invoked": "Render started"},
              annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
    async def render_package(package: P.Package, files: list[P.FileRef] | None = None) -> dict[str, Any]:
        """Start rendering a full vertical reel. `package.rows` are the script rows in order; each row has `narration` (what Daniel says),
        an `image` (https URL, 'file:<file_name>' / 'file:<index>' for an image attached in `files`, or a small data: URI) or a `quote` card,
        an optional `motion`, optional `extra_shots` that start at a phrase of the row, and optional `caption` if the on-screen text differs.
        Everything is validated first (text limits, a ~3000-character voice budget, every image downloaded and decoded); problems come back
        as one clear error. On success it returns a job_id immediately: rendering takes about 3-8 minutes, so call render_job_status(job_id)
        every 30-60 s until state is 'done' and then give the user the download_url. One job runs at a time."""
        import os
        key = os.environ.get("ELEVENLABS_API_KEY", "")
        needs_tts = any(not r.audio for r in package.rows)
        if needs_tts and not key:
            raise RuntimeError("The server has no ElevenLabs key configured.")
        if not jobs.acquire("package"):
            raise RuntimeError("Another render is running; wait for it to finish (render_job_status) and try again.")
        started = False
        try:
            try:
                v = await asyncio.to_thread(P.validate, cfg, jobs, package, files or [])
            except P.PackageError as e:
                raise ValueError("Package not accepted: " + str(e))
            meta = v["meta"]
            if meta["tts_chars"]: jobs.budget(meta["tts_chars"])
            jobs.jobs[meta["job_id"]] = st = dict(state="queued", progress=0.0, created=time.time(), meta=meta, rows_voiced=0, tts_chars_used=0)
            threading.Thread(target=P.run_job, args=(cfg, jobs, v, key), daemon=True).start(); started = True
        except P.PackageError as e:
            raise ValueError("Package not accepted: " + str(e))
        finally:
            if not started: jobs.release()
        return dict(job_id=meta["job_id"], state="queued", title=meta["title"], rows=meta["rows"], words=meta["words"],
                    voice_characters=meta["tts_chars"], warnings=meta["warnings"],
                    next_step="Call render_job_status with this job_id every 30-60 seconds until state is 'done' (usually 3-8 minutes).")

    @mcp.tool(title="Render job status", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def render_job_status(job_id: str, wait_seconds: int = 20) -> dict[str, Any]:
        """Progress of a render_package job. Waits up to `wait_seconds` (0-45) for it to finish. When state is 'done' the result has a
        fresh private download_url (valid 15 minutes; call again for a new one), duration, rows and word count. state 'failed' has the error."""
        st = jobs.jobs.get(job_id)
        if not st:
            raise ValueError("Unknown job_id (jobs are kept about an hour, and are lost if the server restarted).")
        end = time.time() + max(0, min(int(wait_seconds or 0), 45))
        while st["state"] not in ("done", "failed") and time.time() < end:
            await asyncio.sleep(1)
        m = st["meta"]
        out = dict(job_id=job_id, state=st["state"], progress=st["progress"], title=m["title"], rows=m["rows"], words=m["words"],
                   rows_voiced=st.get("rows_voiced", 0), voice_characters_used=st.get("tts_chars_used", 0), warnings=m["warnings"],
                   elapsed_seconds=round((st.get("finished") or time.time()) - st["created"], 1))
        if st["state"] == "done":
            url, exp = signed_url(cfg, secret, job_id); r = st["result"]
            out.update(download_url=url, expires_in_seconds=cfg.download_ttl, file_name=m["file"], duration_seconds=r["duration_seconds"],
                       width=r["width"], height=r["height"], size_bytes=r["size_bytes"], audio_codec=r["audio_codec"])
        elif st["state"] == "failed":
            out["error"] = st.get("error")
        else:
            out["next_step"] = "Still working; call render_job_status again in 30-60 seconds."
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
    t = mcp._tool_manager.get_tool("render_package")
    sch = _simplify(_inline(t.parameters))
    sch["properties"]["files"] = {"type": "array", "items": _file_schema, "description":
        "Images (or override audio) attached in ChatGPT. Refer to them from rows as 'file:<file_name>' or 'file:<index>'."}
    t.parameters = sch

    async def healthz(_: Request) -> Response:
        return JSONResponse({"ok": True})
    # Cloud Run's front end reserves /healthz on *.run.app (returns its own 404), so also serve /health.
    mcp.custom_route("/healthz", methods=["GET"])(healthz)
    mcp.custom_route("/health", methods=["GET"])(healthz)

    @mcp.custom_route("/downloads/{job_id}", methods=["GET"])
    async def download(request: Request) -> Response:
        job_id = request.path_params["job_id"]; q = request.query_params
        if not R.JOB_ID_RE.match(job_id) or not verify_signed(secret, job_id, q.get("exp", ""), q.get("sig", "")):
            return JSONResponse({"error": "invalid or expired link"}, status_code=403)
        jd = cfg.jobs_dir / job_id; name = f"{R.OUTPUT_NAME}.mp4"; dl_name = f"benson_row1_{job_id[:8]}.mp4"
        try:
            meta = json.loads((jd / "meta.json").read_text()); name = meta.get("file") or name; dl_name = meta.get("file") or dl_name
        except Exception:
            pass
        f = jd / name
        if "/" in name or not f.is_file():
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(f, media_type="video/mp4", filename=dl_name,
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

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
