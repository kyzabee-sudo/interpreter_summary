"""render_package end-to-end. Never prints keys or tokens.
Local:  .venv/bin/python tests/package_flow.py            (own server; override audio from the fixture, so no ElevenLabs credits)
Remote: MCP_TOKEN=... BASE=https://host .venv/bin/python tests/package_flow.py --tts   (real Daniel TTS, ~450 characters)"""
import asyncio, base64, copy, io, json, os, secrets, subprocess, sys, time
from pathlib import Path
import httpx
from PIL import Image
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

ROOT = Path(__file__).resolve().parent.parent
REMOTE = bool(os.environ.get("BASE")); TTS = "--tts" in sys.argv
PORT = int(os.environ.get("TEST_PORT", "3920")); BASE = os.environ.get("BASE", f"http://127.0.0.1:{PORT}").rstrip("/")
KEY = os.environ.get("MCP_TOKEN") or secrets.token_hex(32); results = []
OUT = ROOT / (("sample_package_live.mp4" if TTS else "sample_package_live_notts.mp4") if REMOTE else "sample_package_local.mp4")


def check(name, cond, detail=""):
    results.append((name, bool(cond))); print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def start():
    env = {**os.environ, "PORT": str(PORT), "PUBLIC_BASE_URL": BASE, "MCP_AUTH_TOKEN": KEY, "JOBS_DIR": str(ROOT / ".test-jobs"), "ALLOW_LOCAL_FETCH": "1"}
    env.setdefault("ELEVENLABS_API_KEY", "unused-in-local-test")
    p = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=ROOT, env=env, stdout=open(ROOT / ".server.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            if httpx.get(BASE + "/health", timeout=1).status_code == 200: return p
        except Exception: time.sleep(0.3)
    p.kill(); raise SystemExit("server did not start")


async def call(s, name, args):
    r = await s.call_tool(name, args)
    return r.isError, (r.structuredContent if not r.isError else " ".join(c.text for c in r.content if hasattr(c, "text")))


async def main():
    p = None if REMOTE else start()
    try:
        async with streamablehttp_client(BASE + "/mcp", headers={"Authorization": f"Bearer {KEY}"}, timeout=120, sse_read_timeout=300) as (rd, wr, _):
            async with ClientSession(rd, wr) as s:
                await s.initialize()
                tools = {t.name: t for t in (await s.list_tools()).tools}
                check("tools listed", set(tools) >= {"renderer_status", "render_benson_row_one", "render_package", "render_job_status", "get_sample_package"}, sorted(tools))
                rp = tools["render_package"]; sch = rp.inputSchema
                check("render_package schema flat: no $ref/$defs/anyOf/oneOf", not any(k in json.dumps(sch) for k in ("$defs", "$ref", "anyOf", "oneOf", "allOf")) and sch.get("type") == "object"
                      and sch["properties"]["package"]["type"] == "object" and (rp.meta or {}).get("openai/fileParams") == ["files"]
                      and sch["properties"]["files"]["items"]["required"] == ["download_url", "file_id"])
                err, sample = await call(s, "get_sample_package", {}); pkg = sample["package"]
                check("sample package", not err and len(pkg["rows"]) == 3)
                # ---- validation errors (no credits spent) ----
                bad = copy.deepcopy(pkg); bad["rows"][0]["image"] = "https://example.invalid/nope.jpg"; bad["rows"][1]["extra_shots"][0]["at"] = "not in the caption"
                bad["rows"][2]["image"] = "http://169.254.169.254/computeMetadata/v1/"
                err, msg = await call(s, "render_package", {"package": bad, "script_approved": True})
                check("bad package rejected with clear errors", err and "not in the row's caption" in msg, msg[:200])
                bad = copy.deepcopy(pkg); bad["rows"][1]["extra_shots"] = []
                bad["rows"][0]["image"] = "https://example.invalid/nope.jpg"; bad["rows"][2]["image"] = "http://169.254.169.254/computeMetadata/v1/"
                err, msg = await call(s, "render_package", {"package": bad, "script_approved": True})
                check("unreachable + metadata-IP images rejected", err and "nope.jpg" in msg and "169.254.169.254" in msg and ("not a public address" in msg.split("169.254.169.254")[-1] or "https" in msg.split("169.254.169.254")[-1]), msg[:300])
                big = copy.deepcopy(pkg); big["rows"] = [dict(pkg["rows"][2], narration=("word " * 120).strip(), extra_shots=[]) for _ in range(6)]
                err, msg = await call(s, "render_package", {"package": big, "script_approved": True})
                check("character cap enforced", err and "per-job cap" in msg, msg[:160])
                err, msg = await call(s, "render_package", {"package": {"title": "x", "rows": []}, "script_approved": True})
                check("empty rows rejected", err and "rows" in msg)
                err, msg = await call(s, "render_job_status", {"job_id": "0" * 32, "wait_seconds": 0})
                check("unknown job id", err)
                # ---- a real render ----
                run = copy.deepcopy(pkg)
                if not TTS:   # local: existing-audio override from the fixture (no ElevenLabs), plus a small base64 image
                    for i, r in enumerate(run["rows"], 1): r["audio"] = f"sample:tts_daniel/r{i:02d}.mp3"
                    if not REMOTE:
                        for r in run["rows"]:
                            r["image"] = r["image"]   # local server serves its own /samples URLs over http (ALLOW_LOCAL_FETCH)
                    buf = io.BytesIO(); Image.new("RGB", (1080, 1920), (40, 90, 100)).save(buf, "JPEG", quality=70)
                    run["rows"][2]["extra_shots"][0]["image"] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
                t0 = time.time(); err, res = await call(s, "render_package", {"package": run, "script_approved": True})
                check("render_package accepted", not err, res if err else {k: res[k] for k in ("rows", "words", "voice_characters", "warnings")})
                if err: return
                jid = res["job_id"]
                err2, again = await call(s, "render_package", {"package": run, "script_approved": True})
                check("second concurrent job refused", err2 and "Another render" in again)
                while True:
                    err, st = await call(s, "render_job_status", {"job_id": jid, "wait_seconds": 30})
                    print(f"  {time.time()-t0:5.0f}s state={st.get('state')} progress={st.get('progress')} voiced={st.get('rows_voiced')} chars={st.get('voice_characters_used')}", flush=True)
                    if err or st["state"] in ("done", "failed"): break
                check("job done", not err and st["state"] == "done", st.get("error") if not err else st)
                if st.get("state") != "done": return
                print("  result:", json.dumps({k: v for k, v in st.items() if k != "download_url"}))
        dl = httpx.get(st["download_url"], timeout=120)
        check("download 200 video/mp4", dl.status_code == 200 and dl.headers.get("content-type") == "video/mp4", f"{len(dl.content)} bytes")
        OUT.write_bytes(dl.content)
        pr = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(OUT)], text=True))
        v = next(x for x in pr["streams"] if x["codec_type"] == "video"); a = next((x for x in pr["streams"] if x["codec_type"] == "audio"), None)
        dur = float(pr["format"]["duration"])
        print(f"  ffprobe {v['width']}x{v['height']} {v['codec_name']} {v['r_frame_rate']} audio={a and a['codec_name']} {a and a['sample_rate']}Hz dur={dur:.2f}s")
        check("1080x1920 h264 30fps + aac", (v["width"], v["height"], v["codec_name"], v["r_frame_rate"]) == (1080, 1920, "h264", "30/1") and a and a["codec_name"] == "aac")
        vd = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(OUT), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True)
        mv = [l for l in vd.stderr.splitlines() if "mean_volume" in l]; print(" ", mv[0].strip() if mv else "no volumedetect")
        check("decodes cleanly, audio not silent", vd.returncode == 0 and mv and float(mv[0].split("mean_volume:")[1].split()[0]) > -40)
        for t in (2.0, dur / 2, dur - 1.0):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(OUT), "-frames:v", "1", str(ROOT / f".frame_{OUT.stem}_{int(t)}.jpg")])
    finally:
        if p: p.terminate(); p.wait(10)
    bad = [n for n, ok in results if not ok]; print(f"\n{len(results)-len(bad)}/{len(results)} checks passed"); sys.exit(1 if bad else 0)

asyncio.run(main())
