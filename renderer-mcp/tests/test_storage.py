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


# --- Regression: Cloud Run 500 "Response size was too large" on cold GCS downloads (Dec 11, 2026) ---
# Cloud Run rejects HTTP/1 responses whose Content-Length exceeds 32 MiB. The GCS fallback declared
# Content-Length = file size, so the 47,497,060-byte Wicke MP4 failed once /tmp was wiped by scale-to-zero.
LIVE_SIZE = 47_497_060
LIMIT = 32 * 1024 * 1024


class SizedBlob(FakeBlob):
    """Blob that reports the real live object's size without holding 47 MB in the fake store."""
    @property
    def size(self): return LIVE_SIZE if self.name in self.s else None


class SizedBucket(FakeBucket):
    def blob(self, name): return SizedBlob(self.objs, name)
    def get_blob(self, name): return SizedBlob(self.objs, name) if name in self.objs else None


def _cold_gcs_app(tmp_path, monkeypatch, sized=True):
    client = FakeClient()
    if sized: client.b = SizedBucket()
    cfg, store = make(tmp_path, monkeypatch, client=client)
    job = cfg.jobs_dir / JOB; job.mkdir(parents=True)
    (job / "clip.mp4").write_bytes(DATA); (job / "meta.json").write_text(json.dumps({"file": "clip.mp4"}))
    assert store.upload_job(job, JOB, "clip.mp4")
    import shutil; shutil.rmtree(cfg.jobs_dir)  # cold container: /tmp is empty
    import app.server as srv; monkeypatch.setattr(srv, "ArtifactStore", lambda c: store)
    return cfg, TestClient(build_app(cfg), base_url="http://testserver")


def test_cold_gcs_download_over_32mib_declares_no_content_length(tmp_path, monkeypatch):
    cfg, c = _cold_gcs_app(tmp_path, monkeypatch)
    r = c.get(link(cfg))
    assert r.status_code == 200 and r.content == DATA
    assert r.headers["content-type"] == "video/mp4" and 'filename="clip.mp4"' in r.headers["content-disposition"]
    assert "content-length" not in r.headers, "Content-Length > 32 MiB makes Cloud Run return 500"


def test_cold_gcs_head_reports_full_size(tmp_path, monkeypatch):
    cfg, c = _cold_gcs_app(tmp_path, monkeypatch)
    r = c.head(link(cfg))
    assert r.status_code == 200 and r.content == b""
    assert r.headers["content-type"] == "video/mp4" and r.headers["content-length"] == str(LIVE_SIZE)
    assert 'filename="clip.mp4"' in r.headers["content-disposition"]


def test_cold_gcs_small_file_keeps_content_length(tmp_path, monkeypatch):
    cfg, c = _cold_gcs_app(tmp_path, monkeypatch, sized=False)
    r = c.get(link(cfg))
    assert r.status_code == 200 and r.content == DATA and r.headers["content-length"] == str(len(DATA))


def test_cold_gcs_range_requests(tmp_path, monkeypatch):
    cfg, c = _cold_gcs_app(tmp_path, monkeypatch, sized=False)
    n = len(DATA)
    r = c.get(link(cfg), headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and r.content == DATA[:100]
    assert r.headers["content-range"] == f"bytes 0-99/{n}" and r.headers["content-length"] == "100"
    r = c.get(link(cfg), headers={"Range": "bytes=-50"})
    assert r.status_code == 206 and r.content == DATA[-50:]
    r = c.get(link(cfg), headers={"Range": "bytes=4000-"})
    assert r.status_code == 206 and r.content == DATA[4000:]
    assert c.get(link(cfg), headers={"Range": f"bytes={n + 5}-"}).status_code == 416


def test_large_local_file_also_omits_content_length(tmp_path, monkeypatch):
    cfg, _ = make(tmp_path, monkeypatch, bucket="")
    job = cfg.jobs_dir / JOB; job.mkdir(parents=True)
    big = b"\x00\x00\x00\x18ftypmp42" + b"y" * (LIMIT + 1024)
    (job / "benson_row1.mp4").write_bytes(big)
    c = TestClient(build_app(cfg), base_url="http://testserver")
    r = c.get(link(cfg))
    assert r.status_code == 200 and r.content == big and "content-length" not in r.headers
    h = c.head(link(cfg)); assert h.status_code == 200 and h.headers["content-length"] == str(len(big))
    rg = c.get(link(cfg), headers={"Range": "bytes=10-19"})
    assert rg.status_code == 206 and rg.content == big[10:20]
