"""End-to-end test: starts the server locally, talks to it with the official MCP Python client, downloads and ffprobes the MP4.
Run: .venv/bin/python tests/e2e_client.py   (token is generated per run and never printed)"""
import asyncio, json, os, secrets, subprocess, sys, time, socket
from pathlib import Path
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("TEST_PORT", "3917")); BASE = f"http://127.0.0.1:{PORT}"
TOKEN = secrets.token_hex(32); results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond))); print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def start(extra=None):
    env = {**os.environ, "PORT": str(PORT), "PUBLIC_BASE_URL": BASE, "MCP_AUTH_TOKEN": TOKEN, "JOBS_DIR": str(ROOT / ".test-jobs"), **(extra or {})}
    p = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=ROOT, env=env, stdout=open(ROOT / ".server.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            if httpx.get(BASE + "/healthz", timeout=1).status_code == 200: return p
        except Exception: time.sleep(0.3)
    p.kill(); raise SystemExit("server did not start; see .server.log")


async def mcp_session(tok=TOKEN):
    return streamablehttp_client(BASE + "/mcp", headers={"Authorization": f"Bearer {tok}"})


async def main():
    p = start()
    try:
        # --- auth ---
        r = httpx.post(BASE + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Accept": "application/json, text/event-stream"})
        check("no token -> 401", r.status_code == 401 and "www-authenticate" in r.headers)
        r = httpx.post(BASE + "/mcp", json={}, headers={"Authorization": "Bearer wrong", "Accept": "application/json, text/event-stream"})
        check("wrong token -> 401", r.status_code == 401)
        check("healthz open", httpx.get(BASE + "/healthz").status_code == 200)
        # --- MCP client ---
        async with streamablehttp_client(BASE + "/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (rd, wr, _):
            async with ClientSession(rd, wr) as s:
                init = await s.initialize(); print("server:", init.serverInfo.name, init.protocolVersion)
                tools = (await s.list_tools()).tools
                names = sorted(t.name for t in tools); check("tools are exactly the two fixed ones", names == ["render_benson_row_one", "renderer_status"], names)
                for t in tools:
                    check(f"{t.name} takes no arguments", not t.inputSchema.get("properties"), json.dumps(t.inputSchema))
                st = (await s.call_tool("renderer_status", {})).structuredContent
                print("renderer_status ->", json.dumps(st, indent=1))
                check("status ok + ffmpeg + fixture", st["ok"] and st["ffmpeg_version"] and st["fixture_present"] and st["renderer_version"])
                t0 = time.time(); res = await s.call_tool("render_benson_row_one", {}); out = res.structuredContent
                check("render not an error", not res.isError, str(res.content)[:200])
                print(f"render_benson_row_one ({time.time()-t0:.1f}s) ->", json.dumps(out, indent=1))
        # --- download + ffprobe ---
        url = out["download_url"]; dl = httpx.get(url, timeout=60)
        check("download 200 video/mp4", dl.status_code == 200 and dl.headers["content-type"] == "video/mp4", dl.headers.get("content-type"))
        mp4 = ROOT / "sample_benson_row1.mp4"; mp4.write_bytes(dl.content)
        pr = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(mp4)], text=True))
        v = next(x for x in pr["streams"] if x["codec_type"] == "video"); a = next(x for x in pr["streams"] if x["codec_type"] == "audio")
        dur = float(pr["format"]["duration"])
        print(f"ffprobe: {v['width']}x{v['height']} {v['codec_name']} {v['r_frame_rate']}fps + {a['codec_name']} {a['sample_rate']}Hz ch={a['channels']} duration={dur:.2f}s size={len(dl.content)}")
        check("1080x1920 h264 30fps", (v["width"], v["height"], v["codec_name"], v["r_frame_rate"]) == (1080, 1920, "h264", "30/1"))
        check("aac audio present, duration 10-25 s", a["codec_name"] == "aac" and 10 < dur < 25, f"{dur:.2f}")
        sil = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(mp4), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
        mv = [l for l in sil.splitlines() if "mean_volume" in l]; print(mv[0].strip() if mv else "no volumedetect")
        check("audio is not silent", mv and float(mv[0].split("mean_volume:")[1].split()[0]) > -50)
        # --- link security ---
        check("tampered signature -> 403", httpx.get(url.rsplit("=", 1)[0] + "=" + "0" * 64).status_code == 403)
        check("bad job id -> 403", httpx.get(BASE + "/downloads/..%2f..%2fetc%2fpasswd?exp=9999999999&sig=x").status_code in (403, 404))
        check("no sig -> 403", httpx.get(url.split("?")[0]).status_code == 403)
    finally:
        p.terminate(); p.wait(10)
    # --- expiry ---
    p = start({"DOWNLOAD_TTL_SECONDS": "2"})
    try:
        async with streamablehttp_client(BASE + "/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (rd, wr, _):
            async with ClientSession(rd, wr) as s:
                out2 = (await s.call_tool("render_benson_row_one", {})).structuredContent
        check("fresh link works", httpx.get(out2["download_url"]).status_code == 200)
        time.sleep(3.2); check("expired link -> 403", httpx.get(out2["download_url"]).status_code == 403)
    finally:
        p.terminate(); p.wait(10)
    bad = [n for n, ok in results if not ok]; print(f"\n{len(results)-len(bad)}/{len(results)} checks passed"); sys.exit(1 if bad else 0)

asyncio.run(main())
