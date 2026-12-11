"""Staged workflow + review_render end to end against a local server (override audio from the fixture: no ElevenLabs credits).
   .venv/bin/python tests/review_flow.py        Never prints keys or tokens."""
import asyncio, copy, json, os, secrets, subprocess, sys, time
from pathlib import Path
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("TEST_PORT", "3921")); BASE = f"http://127.0.0.1:{PORT}"; KEY = secrets.token_hex(32); results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond))); print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def start():
    env = {**os.environ, "PORT": str(PORT), "PUBLIC_BASE_URL": BASE, "MCP_AUTH_TOKEN": KEY, "JOBS_DIR": str(ROOT / ".test-jobs"), "ALLOW_LOCAL_FETCH": "1"}
    p = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=ROOT, env=env, stdout=open(ROOT / ".server.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            if httpx.get(BASE + "/health", timeout=1).status_code == 200: return p
        except Exception: time.sleep(0.3)
    p.kill(); raise SystemExit("server did not start")


async def call(s, name, args):
    r = await s.call_tool(name, args)
    texts = [c.text for c in r.content if getattr(c, "type", "") == "text"]; imgs = [c for c in r.content if getattr(c, "type", "") == "image"]
    return r.isError, texts, imgs


async def main():
    p = start()
    try:
        async with streamablehttp_client(BASE + "/mcp", headers={"Authorization": f"Bearer {KEY}"}, timeout=120, sse_read_timeout=300) as (rd, wr, _):
            async with ClientSession(rd, wr) as s:
                await s.initialize()
                tools = {t.name: t for t in (await s.list_tools()).tools}
                check("new tools listed", set(tools) >= {"parse_lay_script", "search_images", "stage_package", "start_render", "render_package", "review_render", "render_job_status"}, sorted(tools))
                for n in ("stage_package", "render_package"):
                    sch = tools[n].inputSchema
                    check(f"{n} schema flat, files shaped for ChatGPT", not any(k in json.dumps(sch) for k in ("$defs", "$ref", "anyOf", "oneOf", "allOf"))
                          and (tools[n].meta or {}).get("openai/fileParams") == ["files"] and sch["properties"]["files"]["items"]["required"] == ["download_url", "file_id"])
                check("review_render takes only job_id/wait/frames/force", set(tools["review_render"].inputSchema["properties"]) == {"job_id", "wait_seconds", "max_frames", "force"})
                # parse_lay_script
                lay = (ROOT / "tests" / "lay_sample.md").read_text(encoding="utf-8")
                err, t, _ = await call(s, "parse_lay_script", {"markdown": lay}); d = json.loads(t[0])
                check("parse_lay_script rows + title-page warning", not err and len(d["rows"]) == 3 and d["title"] == "Copper Tokens" and any("title page" in w for w in d["warnings"]), d.get("warnings"))
                err, t, _ = await call(s, "parse_lay_script", {"markdown": "no table here"})
                check("parse_lay_script rejects non-script", err)
                # staging
                err, t, _ = await call(s, "get_sample_package", {}); pkg = json.loads(t[0])["package"]
                for i, r in enumerate(pkg["rows"], 1): r["audio"] = f"sample:tts_daniel/r{i:02d}.mp3"
                err, t, _ = await call(s, "render_package", {"package": pkg})
                check("render_package refuses without script_approved", err and "stage_package first" in t[0], t[0][:120])
                rep = copy.deepcopy(pkg); url = pkg["rows"][0]["image"]
                for r in rep["rows"]:
                    r["image"] = url
                    for sh in r["extra_shots"]:
                        if "image" in sh: sh["image"] = url
                err, t, _ = await call(s, "stage_package", {"package": rep})
                check("one picture on every shot is rejected", err and "picture variety" in t[0], t[0][:260])
                err, t, _ = await call(s, "stage_package", {"package": dict(rep, allow_repeated_images=True)})
                check("allow_repeated_images overrides (with a warning)", not err and "picture variety" in json.loads(t[0])["warnings"][-1], t[0][:100] if err else "")
                err, t, imgs = await call(s, "stage_package", {"package": pkg}); st = json.loads(t[0])
                check("stage_package returns approval table + picture sheet, nothing started", not err and st["state"] == "staged" and "| # | Narration" in st["script_for_approval_markdown"]
                      and len(imgs) == 1 and imgs[0].mimeType == "image/jpeg", st.get("warnings"))
                jid = st["job_id"]
                err, t, _ = await call(s, "render_job_status", {"job_id": jid, "wait_seconds": 0}); check("staged job reports state staged", not err and json.loads(t[0])["state"] == "staged")
                err, t, _ = await call(s, "start_render", {"job_id": jid})
                check("start_render refuses without script_approved", err and "approval" in t[0], t[0][:100])
                err, t, _ = await call(s, "review_render", {"job_id": jid, "wait_seconds": 0})
                check("review_render refuses before the render is done", err and "staged" in t[0], t[0][:100])
                err, t, _ = await call(s, "start_render", {"job_id": jid, "script_approved": True}); check("start_render accepted", not err, t[0][:150])
                t0 = time.time()
                while True:
                    err, t, _ = await call(s, "render_job_status", {"job_id": jid, "wait_seconds": 30}); sj = json.loads(t[0])
                    print(f"  {time.time()-t0:4.0f}s {sj['state']} {sj['progress']}", flush=True)
                    if sj["state"] in ("done", "failed"): break
                check("render done", sj["state"] == "done", sj.get("error"))
                err, t, _ = await call(s, "start_render", {"job_id": jid, "script_approved": True}); check("cannot start twice", err)
                # review
                t0 = time.time()
                while True:
                    err, t, imgs = await call(s, "review_render", {"job_id": jid, "wait_seconds": 30, "max_frames": 4}); rj = json.loads(t[0])
                    print(f"  review {time.time()-t0:4.0f}s {rj.get('state')}", flush=True)
                    if err or rj.get("state") != "running": break
                check("review_render finished with report + images", not err and rj["state"] == "done" and len(rj["checks"]) >= 12 and len(imgs) >= 3 and all(i.mimeType == "image/jpeg" for i in imgs),
                      f"{len(rj.get('checks', []))} checks, {len(imgs)} images")
                names = [c["item"] for c in rj["checks"]]
                check("report includes layout/loudness/sync/logo/variety/pace", all(any(k in n for n in names) for k in ("caption layout", "loudness", "caption/audio sync", "logo", "picture variety", "speech pace")))
                check("listen-through reported (skipped is fine without STT permission)", "listen_through" in rj, json.dumps(rj["listen_through"])[:200])
                print("  failed checks:", rj["failed"])
                err, t, imgs2 = await call(s, "review_render", {"job_id": jid, "wait_seconds": 0}); check("second review is served from the saved result", not err and json.loads(t[0])["state"] == "done")
                err, t, _ = await call(s, "search_images", {"query": "Thomas Paine portrait", "limit": 3}); sr = json.loads(t[0]) if not err else {}
                check("search_images returns https urls with credits", not err and sr["results"] and all(r["image_url"].startswith("https://") and r["credit"] for r in sr["results"]), t[0][:120] if err else len(sr["results"]))
    finally:
        p.terminate(); p.wait(10)
    bad = [n for n, ok in results if not ok]; print(f"\n{len(results)-len(bad)}/{len(results)} checks passed"); sys.exit(1 if bad else 0)

asyncio.run(main())
