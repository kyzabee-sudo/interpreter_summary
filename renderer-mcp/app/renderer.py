"""Fixed Benson row-one render. No caller-supplied paths or arguments ever reach this module."""
import hashlib, json, re, shutil, subprocess, sys, time, uuid
from pathlib import Path
from .config import Config

ROW = 1
OUTPUT_NAME = "benson_row1"
JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def ffmpeg_version() -> str | None:
    try:
        out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=10).stdout
        return out.splitlines()[0] if out else None
    except Exception:
        return None


def renderer_version(cfg: Config) -> str | None:
    f = cfg.renderer_dir / "render.py"
    if not f.exists():
        return None
    return "cvt/tools/video render.py sha256:" + hashlib.sha256(f.read_bytes()).hexdigest()[:12]


def _tts_dir(cfg: Config) -> Path:
    return cfg.fixture_dir / ("tts_xai" if cfg.fixture_audio == "xai" else "tts_daniel")


def fixture_report(cfg: Config) -> dict:
    fx = cfg.fixture_dir; tts = _tts_dir(cfg)
    need = [fx / "project.json", fx / "script.json", fx / "images", tts / "r01.mp3", tts / "r01.json",
            cfg.renderer_dir / "assets" / "interpreter_logo.png"]
    missing = [str(p.relative_to(cfg.fixture_dir.parent.parent)) if cfg.fixture_dir.parent.parent in p.parents else str(p) for p in need if not p.exists()]
    return dict(present=not missing, missing=missing, name="Benson - A Skeptic among Visionaries (Interpreter 70_12)",
                audio=cfg.fixture_audio, rows=len(json.load(open(fx / "script.json", encoding="utf-8"))) if (fx / "script.json").exists() else 0,
                images=len(list((fx / "images").glob("*.*"))) if (fx / "images").exists() else 0)


def build_row_project(cfg: Config, job: Path) -> Path:
    """Derive a one-row project from the saved Benson project (row 1 script, row 1 scenes, row 1 audio)."""
    P = json.load(open(cfg.fixture_dir / "project.json", encoding="utf-8"))
    script = json.load(open(cfg.fixture_dir / "script.json", encoding="utf-8"))
    tts_src = _tts_dir(cfg); tts = job / "tts"; tts.mkdir()
    for ext in ("mp3", "json"):
        shutil.copy(tts_src / f"r{ROW:02d}.{ext}", tts / f"r{ROW:02d}.{ext}")
    P.pop("_note", None)
    P["script"] = [script[ROW - 1]]
    P["scenes"] = [s for s in P["scenes"] if s["row"] == ROW]
    P["tts_dir"] = "tts"
    P["images_dir"] = str((cfg.fixture_dir / "images").resolve())
    P["settings"] = {"logo": str((cfg.renderer_dir / "assets" / "interpreter_logo.png").resolve())}
    P["output_name"] = OUTPUT_NAME
    out = job / "project.json"
    json.dump(P, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return out


def _probe(mp4: Path) -> dict:
    r = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(mp4)], text=True))
    v = next(s for s in r["streams"] if s["codec_type"] == "video"); a = next((s for s in r["streams"] if s["codec_type"] == "audio"), None)
    return dict(duration_seconds=round(float(r["format"]["duration"]), 2), width=v["width"], height=v["height"], video_codec=v["codec_name"],
                fps=v["r_frame_rate"], audio_codec=a["codec_name"] if a else None, size_bytes=int(r["format"]["size"]))


def cleanup_old_jobs(cfg: Config) -> None:
    if not cfg.jobs_dir.exists():
        return
    now = time.time()
    for d in cfg.jobs_dir.iterdir():
        if JOB_ID_RE.match(d.name) and now - d.stat().st_mtime > cfg.job_retention:
            shutil.rmtree(d, ignore_errors=True)


def render_row_one(cfg: Config, store=None) -> dict:
    """Blocking. Fixed command: python renderer/render.py <job>/project.json --out <job>/out --name benson_row1"""
    cfg.jobs_dir.mkdir(parents=True, exist_ok=True); cleanup_old_jobs(cfg)
    job_id = uuid.uuid4().hex; job = cfg.jobs_dir / job_id; job.mkdir()
    project = build_row_project(cfg, job); out = job / "out"
    cmd = [sys.executable, str(cfg.renderer_dir / "render.py"), str(project), "--out", str(out), "--name", OUTPUT_NAME, "--jobs", str(cfg.render_jobs)]
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=job, capture_output=True, text=True, timeout=cfg.render_timeout,
                          env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(job), "LANG": "C.UTF-8"})
    (job / "render.log").write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
    mp4 = out / f"{OUTPUT_NAME}.mp4"
    if proc.returncode != 0 or not mp4.exists():
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-8:]
        raise RuntimeError(f"render failed (rc={proc.returncode}); last log lines: " + " | ".join(tail))
    final = job / f"{OUTPUT_NAME}.mp4"; shutil.move(str(mp4), final); shutil.rmtree(out, ignore_errors=True)
    info = _probe(final); info.update(job_id=job_id, render_seconds=round(time.time() - t0, 1), row=ROW, audio=cfg.fixture_audio)
    (job / "meta.json").write_text(json.dumps(info), encoding="utf-8")
    if store is not None: store.upload_job(job, job_id, final.name)
    return info
