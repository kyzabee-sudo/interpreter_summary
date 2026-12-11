"""Offline tests for GCS-backed downloads (fake GCS client; no network, no credits):  .venv/bin/python -m pytest tests -q"""
import io, json, sys, time
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from starlette.testclient import TestClient
from app.config import Config
from app.security import sign, signing_secret
from app.server import build_app
from app.storage import ArtifactStore

JOB = "ab" * 16
DATA = b"\x00\x00\x00\x18ftypmp42" + b"x" * 5000


class FakeBlob:
    def __init__(self, store, name): self.s, self.name = store, name
    @property
    def size(self): return len(self.s[self.name]) if self.name in self.s else None
    def exists(self): return self.name in self.s
    def upload_from_filename(self, fn, content_type=None): self.s[self.name] = Path(fn).read_bytes()
    def download_as_bytes(self): return self.s[self.name]
    def open(self, mode="rb", chunk_size=None): return io.BytesIO(self.s[self.name])


class FakeBucket:
    def __init__(self): self.objs = {}
    def blob(self, name): return FakeBlob(self.objs, name)
    def get_blob(self, name): return FakeBlob(self.objs, name) if name in self.objs else None


class FakeClient:
    def __init__(self): self.b = FakeBucket()
    def bucket(self, name): return self.b


def make(tmp_path, monkeypatch, bucket="test-bucket", client=None):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "t" * 32); monkeypatch.setenv("PUBLIC_BASE_URL", "http://testserver")
    monkeypatch.setenv("JOBS_DIR", str(tmp_path / "jobs")); monkeypatch.setenv("GCS_BUCKET", bucket)
    cfg = Config()
    return cfg, ArtifactStore(cfg, client=client)


def link(cfg, job=JOB, exp=None):
    exp = exp or int(time.time()) + 600
    return f"/downloads/{job}?exp={exp}&sig={sign(signing_secret(cfg), job, exp)}"


def test_defaults(monkeypatch):
    monkeypatch.delenv("DOWNLOAD_TTL_SECONDS", raising=False); monkeypatch.delenv("GCS_BUCKET", raising=False)
    c = Config()
    assert c.download_ttl == 604800 and c.gcs_bucket == "" and not ArtifactStore(c).enabled


def test_signing_secret_is_stable_across_restarts(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "t" * 32); monkeypatch.delenv("SIGNING_SECRET", raising=False)
    assert signing_secret(Config()) == signing_secret(Config())


def test_key_validation():
    with pytest.raises(ValueError): ArtifactStore.key("../x", "a.mp4")
    with pytest.raises(ValueError): ArtifactStore.key(JOB, "../a.mp4")
    assert ArtifactStore.key(JOB, "a.mp4") == f"jobs/{JOB}/a.mp4"


def test_upload_and_gcs_download_after_local_loss(tmp_path, monkeypatch):
    client = FakeClient(); cfg, store = make(tmp_path, monkeypatch, client=client)
    job = cfg.jobs_dir / JOB; job.mkdir(parents=True)
    (job / "clip.mp4").write_bytes(DATA); (job / "meta.json").write_text(json.dumps({"file": "clip.mp4", "title": "T"}))
    assert store.upload_job(job, JOB, "clip.mp4")
    assert f"jobs/{JOB}/clip.mp4" in client.b.objs and f"jobs/{JOB}/meta.json" in client.b.objs
    import shutil; shutil.rmtree(job)  # simulate scale-to-zero wiping /tmp
    import app.server as srv; monkeypatch.setattr(srv, "ArtifactStore", lambda c: store)
    c = TestClient(build_app(cfg), base_url="http://testserver")
    r = c.get(link(cfg))
    assert r.status_code == 200 and r.content == DATA
    assert r.headers["content-type"] == "video/mp4" and 'filename="clip.mp4"' in r.headers["content-disposition"]
    assert c.get(link(cfg, exp=int(time.time()) - 5)).status_code == 403          # expired
    assert c.get(f"/downloads/{JOB}?exp={int(time.time())+60}&sig=bad").status_code == 403  # bad signature


def test_local_file_served_without_gcs(tmp_path, monkeypatch):
    cfg, _ = make(tmp_path, monkeypatch, bucket="")
    job = cfg.jobs_dir / JOB; job.mkdir(parents=True)
    (job / "benson_row1.mp4").write_bytes(DATA)
    c = TestClient(build_app(cfg), base_url="http://testserver")
    r = c.get(link(cfg)); assert r.status_code == 200 and r.content == DATA
    assert c.get(link(cfg, job="cd" * 16)).status_code == 404


def test_missing_in_gcs_is_404_and_upload_failure_is_swallowed(tmp_path, monkeypatch):
    client = FakeClient(); cfg, store = make(tmp_path, monkeypatch, client=client)
    import app.server as srv; monkeypatch.setattr(srv, "ArtifactStore", lambda c: store)
    assert TestClient(build_app(cfg), base_url="http://testserver").get(link(cfg)).status_code == 404
    assert store.upload_job(tmp_path, JOB, "nope.mp4") is False  # file missing -> logged, not raised
