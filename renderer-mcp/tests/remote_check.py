"""Remote check against a deployed server. Usage: MCP_TOKEN=... BASE=https://host python tests/remote_check.py (token never printed)"""
import asyncio, json, os, subprocess, time, httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
BASE = os.environ["BASE"].rstrip("/"); TOK = os.environ["MCP_TOKEN"]
H = {"Accept": "application/json, text/event-stream"}
def chk(n, c, d=""): print(("PASS " if c else "FAIL ") + n + (f" [{d}]" if d else ""), flush=True)
async def main():
    chk("healthz", httpx.get(BASE + "/health", timeout=60).status_code == 200)
    r = httpx.post(BASE + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=H, timeout=30)
    chk("no token -> 401", r.status_code == 401, r.status_code)
    r = httpx.post(BASE + "/mcp", json={}, headers={**H, "Authorization": "Bearer wrong"}, timeout=30)
    chk("wrong token -> 401", r.status_code == 401, r.status_code)
    async with streamablehttp_client(BASE + "/mcp", headers={"Authorization": f"Bearer {TOK}"}, timeout=700, sse_read_timeout=700) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            names = sorted(t.name for t in (await s.list_tools()).tools); chk("tools", {"render_benson_row_one", "renderer_status"} <= set(names), names)
            st = (await s.call_tool("renderer_status", {})).structuredContent; print("status:", json.dumps({k: v for k, v in st.items()}))
            t0 = time.time(); res = await s.call_tool("render_benson_row_one", {}); dt = time.time() - t0
            out = res.structuredContent; chk("render ok", not res.isError, f"{dt:.1f}s")
            print("render:", json.dumps({k: (v if k != "download_url" else v.split("?")[0]) for k, v in out.items()}))
    url = out["download_url"]; chk("url on public base", url.startswith(BASE))
    dl = httpx.get(url, timeout=120); chk("download 200 video/mp4", dl.status_code == 200 and dl.headers.get("content-type") == "video/mp4", f"{len(dl.content)} bytes")
    open("/tmp/remote_row1.mp4", "wb").write(dl.content)
    pr = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", "/tmp/remote_row1.mp4"], text=True))
    v = next(x for x in pr["streams"] if x["codec_type"] == "video"); a = next(x for x in pr["streams"] if x["codec_type"] == "audio")
    print(f"ffprobe {v['width']}x{v['height']} {v['codec_name']} {v['r_frame_rate']} + {a['codec_name']} dur={float(pr['format']['duration']):.2f}s")
    sil = subprocess.run(["ffmpeg", "-hide_banner", "-i", "/tmp/remote_row1.mp4", "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True)
    print([l.strip() for l in sil.stderr.splitlines() if "mean_volume" in l], "decode rc", sil.returncode)
    chk("tampered sig -> 403", httpx.get(url.rsplit("=", 1)[0] + "=" + "0" * 64, timeout=30).status_code == 403)
    chk("no sig -> 403", httpx.get(url.split("?")[0], timeout=30).status_code == 403)
asyncio.run(main())
