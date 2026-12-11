"""Offline tests for automatic TTS audio reuse (fake GCS + fake ElevenLabs; no network, no credits):
   .venv/bin/python -m pytest tests/test_tts_cache.py -q"""
import io, json, shutil, subprocess, sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import package as P
from app.config import Config
from app.storage import ArtifactStore
from app.tts_cache import TTSCache, cache_key

BASE = dict(voice_id="voiceA", model_id="eleven_v4", output_format="mp3_44100_128", seed=1803,
            voice_settings={"stability": 0.65, "similarity_boost": 0.7}, text="Hello there.", previous_text=None, next_text="Next row.")


class FakeBlob:
    def __init__(self, store, name): self.s, self.name = store, name
    def exists(self): return self.name in self.s
    def upload_from_filename(self, fn, content_type=None): self.s[self.name] = Path(fn).read_bytes()
    def download_as_bytes(self): return self.s[self.name]


class FakeBucket:
    def __init__(self): self.objs = {}
    def blob(self, name): return FakeBlob(self.objs, name)


class FakeClient:
    def __init__(self): self.b = FakeBucket()
    def bucket(self, name): return self.b


class BrokenClient:
    def bucket(self, name): raise RuntimeError("GCS down")


def test_cache_key_is_stable_and_sensitive():
    k = cache_key(**BASE)
    assert k == cache_key(**dict(BASE)) and len(k) == 64
    assert k == cache_key(**{**BASE, "voice_settings": {"similarity_boost": 0.7, "stability": 0.65}})  # dict order irrelevant
    assert k == cache_key(**{**BASE, "previous_text": ""})  # None and "" both mean "no neighbour"
    for change in ({"voice_id": "voiceB"}, {"model_id": "eleven_v3"}, {"text": "Hello there!"}, {"seed": 1},
                   {"voice_settings": {"stability": 0.5, "similarity_boost": 0.7}}, {"output_format": "mp3_22050_32"},
                   {"previous_text": "Prev."}, {"next_text": "Other next."}, {"next_text": None}):
        assert cache_key(**{**BASE, **change}) != k, change


def _store(monkeypatch, client, bucket="b"):
    monkeypatch.setenv("GCS_BUCKET", bucket)
    return ArtifactStore(Config(), client=client)


def test_miss_then_populate_then_hit_local_and_gcs(tmp_path, monkeypatch):
    client = FakeClient(); store = _store(monkeypatch, client)
    c1 = TTSCache(store, local_dir=tmp_path / "local1")
    key = cache_key(**BASE)
    assert c1.get(key, tmp_path / "r01.mp3") is None                      # miss
    src = tmp_path / "src.mp3"; src.write_bytes(b"ID3fake-mp3")
    meta = {"characters": ["H", "i"], "times": [[0.0, 0.1], [0.1, 0.2]], "dur": 0.3}
    c1.put(key, src, meta)
    assert f"tts-cache/{key}.mp3" in client.b.objs and f"tts-cache/{key}.json" in client.b.objs
    assert (tmp_path / "local1" / f"{key}.mp3").is_file()
    # warm container: local hit
    assert c1.get(key, tmp_path / "a.mp3") == meta and (tmp_path / "a.mp3").read_bytes() == b"ID3fake-mp3"
    # cold container (new local dir, e.g. after scale-to-zero): GCS hit, and local gets refilled
    c2 = TTSCache(store, local_dir=tmp_path / "local2")
    assert c2.get(key, tmp_path / "b.mp3") == meta and (tmp_path / "b.mp3").read_bytes() == b"ID3fake-mp3"
    assert (tmp_path / "local2" / f"{key}.json").is_file()


def test_cache_errors_never_raise(tmp_path, monkeypatch):
    store = _store(monkeypatch, BrokenClient())
    c = TTSCache(store, local_dir=tmp_path / "l")
    key = cache_key(**BASE)
    assert c.get(key, tmp_path / "x.mp3") is None
    src = tmp_path / "s.mp3"; src.write_bytes(b"m")
    c.put(key, src, {"characters": ["a"], "times": [[0, 1]]})             # GCS upload fails: ignored
    assert c.get(key, tmp_path / "y.mp3") is not None                     # local layer still serves it
    c.put(key, tmp_path / "missing.mp3", {})                              # unreadable source: ignored


def _png(path):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (800, 1200), (30, 60, 90)); ImageDraw.Draw(im).ellipse((100, 200, 700, 900), fill=(200, 150, 40))
    im.save(path)


def _mp3(path):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=1.2", "-b:a", "128k", str(path)], check=True)


def _alignment(text):
    chars = list(text); step = 1.0 / max(1, len(chars))
    return chars, [(round(j * step, 4), round((j + 1) * step, 4)) for j in range(len(chars))]


@pytest.fixture
def fake_tts(monkeypatch, tmp_path):
    calls = []
    sample = tmp_path / "sample.mp3"; _mp3(sample)
    def fake(key, voice, text, prev, nxt):
        calls.append(text); chars, times = _alignment(text)
        return sample.read_bytes(), chars, times, len(text)
    monkeypatch.setattr(P, "eleven_tts", fake)
    return calls


def _validated(cfg, jobs, tmp_path, img, narrations):
    import base64
    uri = "data:image/png;base64," + base64.b64encode((tmp_path / img).read_bytes()).decode()
    pkg = P.Package(title="Cache test", rows=[P.Row(narration=n, image=uri) for n in narrations])
    return P.validate(cfg, jobs, pkg, [])


def _run(cfg, jobs, v, key="k"):
    meta = v["meta"]
    jobs.jobs[meta["job_id"]] = dict(state="queued", progress=0.0, created=0, meta=meta, rows_voiced=0, tts_chars_used=0)
    jobs.acquire("t")
    P.run_job(cfg, jobs, v, key)
    return jobs.jobs[meta["job_id"]]


def test_run_job_miss_populates_then_hit_skips_tts_and_keeps_timestamps(tmp_path, monkeypatch, fake_tts):
    if not shutil.which("ffmpeg"): pytest.skip("ffmpeg required")
    monkeypatch.setenv("JOBS_DIR", str(tmp_path / "jobs")); monkeypatch.setenv("GCS_BUCKET", "b")
    monkeypatch.setenv("TTS_CACHE_DIR", str(tmp_path / "local"))
    cfg = Config(); client = FakeClient(); store = ArtifactStore(cfg, client=client); jobs = P.Jobs(cfg, store)
    img = "cache_test_img.png"; _png(tmp_path / img)
    if True:
        narr = ["The first row says something about history.", "The second row continues the story of the people.", "The third row ends the short test."]
        v1 = _validated(cfg, jobs, tmp_path, img, narr)
        st1 = _run(cfg, jobs, v1)
        assert st1["state"] == "done", st1.get("error")
        assert len(fake_tts) == 3 and st1["tts_cache_misses"] == 3 and st1["tts_cache_hits"] == 0
        assert st1["tts_chars_used"] > 0
        assert sum(1 for n in client.b.objs if n.startswith("tts-cache/") and n.endswith(".mp3")) == 3
        j1 = {p.name: json.loads(p.read_text()) for p in (v1["job"] / "tts").glob("r*.json")}
        m1 = {p.name: p.read_bytes() for p in (v1["job"] / "tts").glob("r*.mp3")}

        # same narration, different pictures/layout -> full reuse, no ElevenLabs calls, identical audio + caption timing
        fake_tts.clear()
        v2 = _validated(cfg, jobs, tmp_path, img, narr)
        st2 = _run(cfg, jobs, v2, key="")          # no ElevenLabs key needed when everything is cached
        assert st2["state"] == "done", st2.get("error")
        assert fake_tts == [] and st2["tts_cache_hits"] == 3 and st2["tts_cache_misses"] == 0
        assert st2["tts_chars_used"] == 0 and st2["meta"]["tts_chars_used"] == 0
        j2 = {p.name: json.loads(p.read_text()) for p in (v2["job"] / "tts").glob("r*.json")}
        m2 = {p.name: p.read_bytes() for p in (v2["job"] / "tts").glob("r*.mp3")}
        assert m1 == m2
        for n in j1: assert j1[n]["ts"] == j2[n]["ts"] and j1[n]["dur"] == j2[n]["dur"]

        # cold container: local cache gone, GCS still has it
        shutil.rmtree(tmp_path / "local")
        v3 = _validated(cfg, jobs, tmp_path, img, narr)
        st3 = _run(cfg, jobs, v3, key="")
        assert st3["state"] == "done" and fake_tts == [] and st3["tts_cache_hits"] == 3

        # edit row 2: row 2 is a miss, and rows 1 and 3 miss too because their stitching neighbour changed
        v4 = _validated(cfg, jobs, tmp_path, img, [narr[0], "The second row now says something different.", narr[2]])
        st4 = _run(cfg, jobs, v4)
        assert st4["state"] == "done" and len(fake_tts) == 3 and st4["tts_cache_misses"] == 3
