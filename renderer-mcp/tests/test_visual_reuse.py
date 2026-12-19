
"""Offline MCP smoke test. A generated tone stands in for narration; no API keys or providers."""
import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

from PIL import Image, ImageDraw
import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import package as P, visual_reuse as VR
from app.config import Config
from app.server import build_app

HEADERS = {"Authorization": "Bearer " + "t" * 32, "Accept": "application/json, text/event-stream"}


def setup(monkeypatch, tmp_path, enabled):
    for k in ("ELEVENLABS_API_KEY", "GCS_BUCKET", "OAUTH_SIGNING_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MCP_AUTH_TOKEN", "t" * 32)
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://testserver")
    monkeypatch.setenv("JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("RENDER_JOBS", "1")
    monkeypatch.setenv("VISUAL_REUSE_ENABLED", "1" if enabled else "0")
    monkeypatch.setattr(P, "eleven_tts", lambda *a, **k: pytest.fail("visual test attempted paid TTS"))
    cfg = Config()
    return cfg, TestClient(build_app(cfg), base_url="http://testserver")


def rpc(c, method, params):
    r = c.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert r.status_code == 200, r.text
    assert "error" not in r.json(), r.text
    return r.json()["result"]


def tool(c, name, **args):
    res = rpc(c, "tools/call", {"name": name, "arguments": args})
    if res.get("isError"):
        return True, res["content"][0]["text"]
    return False, res.get("structuredContent") or json.loads(res["content"][0]["text"])


def image(color, shape):
    f = io.BytesIO()
    im = Image.new("RGB", (650, 800), color)
    d = ImageDraw.Draw(im)
    if shape == "circle":
        d.ellipse((25, 100, 400, 550), fill="white")
    else:
        d.polygon([(0, 0), (630, 520), (0, 800)], fill="yellow")
    im.save(f, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(f.getvalue()).decode()


def wait_for(c, token):
    for _ in range(24):
        bad, result = tool(c, "render_job_status", job_id=token, wait_seconds=5)
        assert not bad, result
        if result["state"] in ("done", "failed"):
            return result
    pytest.fail("test render timed out")


def test_feature_flag_absent(tmp_path, monkeypatch):
    _, client = setup(monkeypatch, tmp_path, False)
    with client:
        names = [t["name"] for t in rpc(client, "tools/list", {})["tools"]]
        assert "stage_visual_revision" not in names


def test_legacy_missing_and_corrupt_fail_closed(tmp_path, monkeypatch):
    cfg, client = setup(monkeypatch, tmp_path, True)
    ident = "a" * 32
    job = cfg.jobs_dir / ident
    job.mkdir(parents=True)
    (job / "meta.json").write_text('{"file":"legacy.mp4"}')
    with client:
        revision = {"source_job_id": ident, "rows": [{"image": "https://invalid.example/never-fetch.jpg"}]}
        bad, err = tool(client, "stage_visual_revision", revision=revision)
        assert bad and VR.UNAVAILABLE in err
        (job / VR.NAME).write_bytes(b"not a zip")
        bad, err = tool(client, "stage_visual_revision", revision=revision)
        assert bad and VR.UNAVAILABLE in err
        assert list(cfg.jobs_dir.iterdir()) == [job]


def test_visual_revision_actual_mcp_and_aac(tmp_path, monkeypatch):
    cfg, client = setup(monkeypatch, tmp_path, True)
    tone = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                                    "sine=frequency=440:duration=1.5", "-f", "mp3", "-"])
    source_media = "data:audio/mp3;base64," + base64.b64encode(tone).decode()
    orig = {"title": "Visual only smoke test", "rows": [
        {"narration": "Watch the quiet lantern glow.", "image": image("navy", "circle"),
         "audio": source_media, "motion": "static"}]}
    with client:
        listed = rpc(client, "tools/list", {})["tools"]
        schema = next(t["inputSchema"] for t in listed if t["name"] == "stage_visual_revision")
        assert "$ref" not in json.dumps(schema)
        bad, initial = tool(client, "render_package", package=orig, script_approved=True)
        assert not bad, initial
        src_id = initial["job_id"]
        orig_result = wait_for(client, src_id)
        assert orig_result["state"] == "done", orig_result
        assert orig_result["visual_reuse_available"]
        assert orig_result["voice_characters_used"] == 0
        first = cfg.jobs_dir / src_id
        rev = {"source_job_id": src_id, "rows": [{"image": image("darkgreen", "triangle"), "motion": "pan_right"}]}
        bad, stage = tool(client, "stage_visual_revision", revision=rev)
        assert not bad, stage
        assert stage["state"] == "staged" and stage["voice_characters"] == 0
        cut_id = stage["job_id"]; second = cfg.jobs_dir / cut_id
        bad, refused = tool(client, "start_render", job_id=cut_id)
        assert bad and "approval" in refused
        bad, started = tool(client, "start_render", job_id=cut_id, script_approved=True)
        assert not bad and started["state"] == "queued", started
        cut = wait_for(client, cut_id)
        assert cut["state"] == "done", cut
        assert cut["visual_source_job_id"] == src_id
        assert cut["voice_characters_used"] == cut["tts_cache_hits"] == cut["tts_cache_misses"] == 0
        assert cut["duration_seconds"] == orig_result["duration_seconds"]
        assert cut["visual_shots"][0]["source_type"] == "hpan"
        assert cut["visual_shots"][0]["move"] == "pan_right"
        first_mp4, second_mp4 = first / orig_result["file_name"], second / cut["file_name"]
        assert first_mp4.read_bytes() != second_mp4.read_bytes()
        assert VR.audio_hash(first_mp4) == VR.audio_hash(second_mp4)
        assert (first / "tts/r01.json").read_bytes() == (second / "tts/r01.json").read_bytes()
        assert (first / "tts/r01.mp3").read_bytes() == (second / "tts/r01.mp3").read_bytes()
        for folder in (first, second):
            assert (folder / VR.NAME).is_file()
        with zipfile.ZipFile(first / VR.NAME) as a, zipfile.ZipFile(second / VR.NAME) as b:
            old, new = (json.loads(z.read("manifest.json")) for z in (a, b))
            assert old["aac"] == new["aac"] and old["timing"] == new["timing"]
        bad, staged_again = tool(client, "stage_visual_revision", revision=rev)
        assert not bad
        missing_id = staged_again["job_id"]
        (cfg.jobs_dir / missing_id / VR.LOCAL_AUDIO).unlink()
        bad, began = tool(client, "start_render", job_id=missing_id, script_approved=True)
        assert not bad, began
        failed = wait_for(client, missing_id)
        assert failed["state"] == "failed"
        assert "missing" in failed["error"]
        assert failed["voice_characters_used"] == 0



def test_storage_cold_start_uses_private_archive(tmp_path, monkeypatch):
    from types import SimpleNamespace
    cfg, _ = setup(monkeypatch, tmp_path, True)
    jid = "f" * 32
    manifest = {"version": 1, "job_id": jid, "rows": [{"caption": "test", "narration": "test"}],
                "settings": {}, "timing": "synthetic", "aac": "SHA256=synthetic"}
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest))
        for name in VR.files_for(1) + [VR.LOCAL_AUDIO]:
            z.writestr(name, name.encode())
    seen = []
    def get(*args):
        seen.append(args)
        return archive.getvalue()
    store = SimpleNamespace(enabled=True, get_meta=lambda _: {"file": "source.mp4"}, get_reuse=get)
    m, assets = VR.load(cfg, store, jid)
    assert seen == [(jid, VR.NAME, VR.MAX_BYTES)]
    assert m == manifest and assets["tts/r01.json"] == b"tts/r01.json"
    with zipfile.ZipFile(archive, "a") as z:
        z.writestr("../not-authorized", "bad entry")
    with pytest.raises(ValueError, match="No exact reuse archive"):
        VR.load(cfg, store, jid)
