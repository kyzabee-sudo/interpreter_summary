#!/usr/bin/env python3
"""Live, synthetic exact-reuse test. No private files or provider calls."""
import base64
import json
import math
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

TAG = r"visual-smoke-[1-9][0-9]{0,19}-[1-9][0-9]{0,9}"
SERVICE = r"renderer-mcp-smoke-(?:590702571129\.us-central1\.run\.app|[a-z0-9]{6,20}-uc\.a\.run\.app)"
ORIGIN = re.compile(rf"https://{TAG}---{SERVICE}")
JOB = re.compile(r"[0-9a-f]{32}")
HASH = re.compile(r"SHA256=[a-f0-9]{64}")
JSON_LIMIT = 2 * 1024 * 1024
VIDEO_LIMIT = 12 * 1024 * 1024
TIME_LIMIT = 450


class SmokeError(RuntimeError):
    pass


def need(condition, message):
    if not condition:
        raise SmokeError(message)


def staging_origin(raw):
    need(bool(ORIGIN.fullmatch(raw)), "Expected a tagged HTTPS origin for the isolated renderer staging service.")
    return raw


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, origin, token):
        self.origin = staging_origin(origin)
        need(bool(re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token)), "Missing or malformed ephemeral renderer token.")
        self.token = token
        self.deadline = time.monotonic() + TIME_LIMIT
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.request_id = 0

    def remaining(self):
        left = self.deadline - time.monotonic()
        need(left > 0, "Synthetic staging smoke timed out.")
        return left

    def read(self, path, label, *, payload=None, limit=JSON_LIMIT, authenticated=True):
        headers = {}
        if payload is not None:
            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
            if authenticated:
                headers["Authorization"] = "Bearer " + self.token
        request = Request(self.origin + path, data=payload, headers=headers)
        try:
            with self.opener.open(request, timeout=min(self.remaining(), 25)) as response:
                data = response.read(limit + 1)
                need(len(data) <= limit, f"{label}: response exceeded the permitted size.")
                return data
        except HTTPError as e:
            code = e.code
            e.close()
            raise SmokeError(f"{label}: HTTP {code}.") from None
        except (URLError, OSError, TimeoutError):
            raise SmokeError(f"{label}: HTTPS request failed.") from None

    def check_auth(self):
        payload = b'{"jsonrpc":"2.0","id":0,"method":"tools/list","params":{}}'
        try:
            self.read("/mcp", "unauthenticated tools/list", payload=payload, authenticated=False)
        except SmokeError as e:
            need(str(e) == "unauthenticated tools/list: HTTP 401.", "Tagged renderer did not return 401 to unauthenticated tools/list.")
        else:
            raise SmokeError("Tagged renderer allowed unauthenticated tools/list.")

    def rpc(self, method, params=None):
        self.request_id += 1
        payload = json.dumps({"jsonrpc": "2.0", "id": self.request_id, "method": method,
                              "params": params or {}}).encode()
        try:
            response = json.loads(self.read("/mcp", method, payload=payload))
        except (ValueError, UnicodeError):
            raise SmokeError(f"{method}: expected the renderer's JSON response.") from None
        need(isinstance(response, dict) and response.get("id") == self.request_id
             and isinstance(response.get("result"), dict), f"{method}: invalid MCP response.")
        return response["result"]

    def tool(self, name, **args):
        envelope = self.rpc("tools/call", {"name": name, "arguments": args})
        need(not envelope.get("isError"), f"{name}: MCP reported an error.")
        result = envelope.get("structuredContent")
        if result is None:
            try:
                result = json.loads(envelope["content"][0]["text"])
            except (KeyError, IndexError, ValueError, TypeError):
                raise SmokeError(f"{name}: missing JSON tool result.") from None
        need(isinstance(result, dict), f"{name}: invalid tool result.")
        return result

    def job(self, jid):
        need(bool(JOB.fullmatch(jid)), "Renderer returned an invalid job ID.")
        while True:
            result = self.tool("render_job_status", job_id=jid, wait_seconds=12)
            need(result.get("job_id") == jid, "Renderer returned a different job ID.")
            if result.get("state") == "done":
                return result
            need(result.get("state") in {"queued", "voice", "layout", "rendering"}, "Synthetic render failed or returned an unexpected state.")
            time.sleep(min(1, self.remaining()))

    def video(self, info, directory, name):
        jid = info["job_id"]
        signed_path = download_path(info.get("download_url"), jid, self.origin)
        # Signed-download GETs must stay on the pinned tag and do not carry the bearer token.
        data = self.read(signed_path, "private synthetic download", limit=VIDEO_LIMIT)
        need(data[4:8] == b"ftyp", "Expected an MP4 response for the synthetic render.")
        file = directory / name
        file.write_bytes(data)
        return file


def download_path(url, jid, expected_origin):
    need(isinstance(url, str) and len(url) < 1024 and bool(JOB.fullmatch(jid)), "Invalid synthetic download metadata.")
    try:
        u = urlsplit(url)
        allowed = "https://" + u.netloc == expected_origin
        query = parse_qs(u.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
        valid = (u.scheme == "https" and allowed and not u.fragment and u.path == f"/downloads/{jid}"
                 and set(query) == {"exp", "sig"}
                 and len(query["exp"]) == len(query["sig"]) == 1
                 and re.fullmatch(r"[1-9][0-9]{0,12}", query["exp"][0])
                 and re.fullmatch(r"[a-f0-9]{64}", query["sig"][0]))
    except ValueError:
        valid = False
    need(valid, "Renderer returned unexpected signed-download metadata.")
    return u.path + "?" + urlencode({"exp": query["exp"][0], "sig": query["sig"][0]})


def ffmpeg(args, label):
    # Child receives no renderer token, bearer token, or source URL.
    try:
        friendly_env = {k: os.environ[k] for k in ("PATH", "LANG") if k in os.environ}
        return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args],
                              capture_output=True, env=friendly_env, check=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        raise SmokeError(f"{label}: FFmpeg failed.") from None


def jpeg(color, draw):
    filter_ = f"color=c={color}:s=736x800:r=1,{draw}"
    return ffmpeg(["-f", "lavfi", "-i", filter_, "-frames:v", "1", "-threads", "1", "-c:v", "mjpeg",
                   "-f", "image2pipe", "-"], "synthetic JPEG")


def fixtures():
    first = jpeg("navy", "drawbox=x=30:y=45:w=300:h=400:color=white:t=fill")
    second = jpeg("darkgreen", "drawbox=x=230:y=140:w=470:h=140:color=yellow:t=fill")
    tone = ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=1.5", "-f", "mp3", "-"], "synthetic audio")
    return tuple(f"data:{kind};base64,{base64.b64encode(data).decode()}"
                 for kind, data in (("image/jpeg", first), ("image/jpeg", second), ("audio/mp3", tone)))


def stream_hash(path, stream):
    digest = ffmpeg(["-i", str(path), "-map", f"0:{stream}:0", "-c", "copy", "-f", "hash", "-hash", "sha256", "-"],
                    "synthetic MP4 stream hash").decode("ascii").strip()
    need(bool(HASH.fullmatch(digest)), "Invalid synthetic stream digest.")
    return digest


def job_id(result):
    jid = result.get("job_id")
    need(isinstance(jid, str) and bool(JOB.fullmatch(jid)), "Renderer returned an invalid job ID.")
    return jid


def smoke_revision(c, directory):
    c.check_auth()
    protocol = c.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                     "clientInfo": {"name": "isolated-renderer-smoke", "version": "1"}})
    need(bool(protocol.get("protocolVersion")), "Renderer did not initialize MCP.")
    names = {t.get("name") for t in c.rpc("tools/list").get("tools", [])}
    need({"renderer_status", "render_package", "render_job_status", "stage_visual_revision", "start_render"} <= names,
         "Visual-revision MCP tool set is unavailable on the tagged revision.")
    status = c.tool("renderer_status")
    need(status.get("render_busy") is False and status.get("elevenlabs_key_configured") is False,
         "Tagged renderer is busy or has an ElevenLabs key; refusing the synthetic smoke.")
    first, second, tone = fixtures()
    baseline = c.tool("render_package", script_approved=True, package={
        "title": "Visual-only staging smoke",
        "rows": [{"narration": "Watch the quiet lantern glow.", "audio": tone, "image": first, "motion": "static"}]})
    before = c.job(job_id(baseline))
    need(before.get("visual_reuse_available") is True and before.get("voice_characters_used") == 0,
         "Synthetic baseline did not archive its timing or spent voice characters.")
    staged = c.tool("stage_visual_revision", revision={
        "source_job_id": before["job_id"], "rows": [{"image": second, "motion": "pan_right"}]})
    need(staged.get("state") == "staged" and staged.get("source_job_id") == before["job_id"]
         and staged.get("voice_characters") == 0, "Visual-only stage did not identify its baseline with zero voice.")
    cut_id = job_id(staged)
    need(cut_id != before["job_id"], "Visual stage reused the baseline job ID.")
    started = c.tool("start_render", job_id=cut_id, script_approved=True)
    need(job_id(started) == cut_id and started.get("state") == "queued", "Visual render was not queued once as expected.")
    after = c.job(cut_id)
    duration = before.get("duration_seconds")
    need(type(duration) in (int, float) and math.isfinite(duration) and duration > 0
         and after.get("duration_seconds") == duration, "Visual-only render changed its duration.")
    need(after.get("visual_source_job_id") == before["job_id"] and
         all(after.get(k) == 0 for k in ("voice_characters_used", "tts_cache_hits", "tts_cache_misses")),
         "Visual-only render lost its baseline association or reported voice/cache activity.")
    shots = after.get("visual_shots") or []
    need(len(shots) == 1 and shots[0].get("source_type") == "hpan" and shots[0].get("move") == "pan_right",
         "Requested lateral pan did not survive renderer layout.")
    a = c.video(before, directory, "baseline.mp4")
    b = c.video(after, directory, "cut.mp4")
    need(stream_hash(a, "a") == stream_hash(b, "a"), "Synthetic MP4s have different encoded audio.")
    need(stream_hash(a, "v") != stream_hash(b, "v"), "Synthetic MP4s have identical visuals.")


def main():
    try:
        origin = staging_origin(os.environ.pop("RENDERER_SMOKE_URL", ""))
        tag = os.environ.pop("RENDERER_SMOKE_TAG", "")
        need(not tag or (re.fullmatch(TAG, tag) and urlsplit(origin).netloc.startswith(tag + "---")),
             "Tagged URL does not match the workflow smoke tag.")
        client = Client(origin, os.environ.pop("RENDERER_SMOKE_TOKEN", ""))
        with tempfile.TemporaryDirectory(prefix="renderer-smoke-") as directory:
            smoke_revision(client, Path(directory))
        print("PASS: synthetic staging revision kept exact encoded audio and duration, changed the visuals, and retained the lateral pan.")
        return 0
    except SmokeError as e:
        print(f"FAIL: {e}")
        return 1
    except Exception:
        # An unexpected parser/transport error may embed URL or response data.
        print("FAIL: unexpected synthetic smoke error (details suppressed).")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

