"""Automatic reuse of ElevenLabs narration: content-addressed cache of each row's TTS clip + alignment.

Key = SHA-256 of canonical JSON of everything that shapes the ElevenLabs request for a row:
  voice_id, model_id, output_format, seed, voice_settings, the exact spoken text sent, and the request-stitching
  context (previous_text / next_text of the neighbouring rows), which also influences the generated audio.
Any change to voice, model, settings, the row's spoken text (incl. pronunciation respellings) or its neighbours
therefore gives a different key.

Stored per key: <key>.mp3 (the clip) and <key>.json (the raw character alignment + duration), so a reused row
gets exactly the same word-level caption timing as the original synthesis. The cached .json is NOT the job's
rNN.json: rNN.json also depends on the row's caption text, so the job rebuilds rNN.json from the cached alignment
with the current caption (identical when the caption is unchanged).

Layers: local dir (TTS_CACHE_DIR, default /tmp/renderer-tts-cache; fast on a warm container) and, when GCS_BUCKET
is set, gs://<bucket>/tts-cache/<key>.{mp3,json} (survives restarts / scale-to-zero). Every cache error is logged
and treated as a miss / ignored, so the cache can never fail a render.
"""
import hashlib, json, logging, os, re
from pathlib import Path

log = logging.getLogger("renderer-mcp.tts-cache")
PREFIX = "tts-cache/"
CACHE_VERSION = 1
_KEY = re.compile(r"^[0-9a-f]{64}$")


def cache_key(*, voice_id: str, model_id: str, output_format: str, seed: int, voice_settings: dict,
              text: str, previous_text: str | None, next_text: str | None) -> str:
    payload = {"v": CACHE_VERSION, "voice_id": voice_id, "model_id": model_id, "output_format": output_format, "seed": seed,
               "voice_settings": voice_settings, "text": text, "previous_text": previous_text or None, "next_text": next_text or None}
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _valid(mp3: bytes | None, meta: dict | None) -> bool:
    try:
        return bool(mp3) and isinstance(meta, dict) and len(meta["characters"]) == len(meta["times"]) and len(meta["characters"]) > 0
    except Exception:
        return False


class TTSCache:
    def __init__(self, store=None, local_dir: Path | str | None = None):
        self.store = store if (store is not None and getattr(store, "enabled", False)) else None
        d = local_dir if local_dir is not None else os.environ.get("TTS_CACHE_DIR", "/tmp/renderer-tts-cache")
        self.local = Path(d) if str(d).strip() and os.environ.get("TTS_CACHE_DISABLED", "") != "1" else None
        self.enabled = self.local is not None or self.store is not None

    # ---- local layer
    def _local_get(self, key: str):
        if self.local is None:
            return None
        try:
            m, j = self.local / f"{key}.mp3", self.local / f"{key}.json"
            if m.is_file() and j.is_file():
                mp3, meta = m.read_bytes(), json.loads(j.read_text(encoding="utf-8"))
                if _valid(mp3, meta):
                    return mp3, meta
        except Exception as e:
            log.warning("tts cache local read failed: %s", type(e).__name__)
        return None

    def _local_put(self, key: str, mp3: bytes, meta_bytes: bytes) -> None:
        if self.local is None:
            return
        try:
            self.local.mkdir(parents=True, exist_ok=True)
            for ext, data in (("mp3", mp3), ("json", meta_bytes)):
                tmp = self.local / f".{key}.{ext}.{os.getpid()}.tmp"
                tmp.write_bytes(data); os.replace(tmp, self.local / f"{key}.{ext}")
        except Exception as e:
            log.warning("tts cache local write failed: %s", type(e).__name__)

    # ---- GCS layer
    def _gcs_get(self, key: str):
        if self.store is None:
            return None
        try:
            b = self.store._b()
            m, j = b.blob(f"{PREFIX}{key}.mp3"), b.blob(f"{PREFIX}{key}.json")
            if m.exists() and j.exists():
                mp3, meta = m.download_as_bytes(), json.loads(j.download_as_bytes())
                if _valid(mp3, meta):
                    return mp3, meta
        except Exception as e:
            log.warning("tts cache GCS read failed: %s", type(e).__name__)
        return None

    def _gcs_put(self, key: str, mp3_path: Path, meta_path: Path) -> None:
        if self.store is None:
            return
        try:
            b = self.store._b()
            b.blob(f"{PREFIX}{key}.mp3").upload_from_filename(str(mp3_path), content_type="audio/mpeg")
            b.blob(f"{PREFIX}{key}.json").upload_from_filename(str(meta_path), content_type="application/json")
        except Exception as e:
            log.warning("tts cache GCS upload failed (ignored): %s", type(e).__name__)

    # ---- public
    def get(self, key: str, mp3_dest: Path) -> dict | None:
        """On hit, write the cached clip to mp3_dest and return the cached alignment dict; None on miss. Never raises."""
        if not self.enabled or not _KEY.match(key):
            return None
        hit = self._local_get(key)
        if hit is None:
            hit = self._gcs_get(key)
            if hit is not None:
                self._local_put(key, hit[0], json.dumps(hit[1], ensure_ascii=False).encode("utf-8"))
        if hit is None:
            return None
        try:
            mp3_dest.write_bytes(hit[0])
        except Exception as e:
            log.warning("tts cache write to job failed: %s", type(e).__name__); return None
        return hit[1]

    def put(self, key: str, mp3_src: Path, meta: dict) -> None:
        """Store a freshly synthesized clip + alignment. Never raises."""
        if not self.enabled or not _KEY.match(key):
            return
        try:
            mp3 = mp3_src.read_bytes(); mb = json.dumps(meta, ensure_ascii=False).encode("utf-8")
        except Exception as e:
            log.warning("tts cache read of new clip failed: %s", type(e).__name__); return
        self._local_put(key, mp3, mb)
        if self.store is not None and self.local is not None:
            self._gcs_put(key, self.local / f"{key}.mp3", self.local / f"{key}.json")
        elif self.store is not None:
            import tempfile
            try:
                with tempfile.TemporaryDirectory() as td:
                    p, q = Path(td) / "a.mp3", Path(td) / "a.json"; p.write_bytes(mp3); q.write_bytes(mb)
                    self._gcs_put(key, p, q)
            except Exception as e:
                log.warning("tts cache GCS upload failed (ignored): %s", type(e).__name__)
