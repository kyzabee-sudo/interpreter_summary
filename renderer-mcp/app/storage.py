"""Optional Google Cloud Storage backing for finished renders, so signed download links survive Cloud Run scale-to-zero.

Layout: gs://<GCS_BUCKET>/jobs/<job_id>/<file>.mp4 and .../meta.json. GCS_BUCKET empty = local-only (tests/dev).
Auth is the Cloud Run service account (Application Default Credentials); no keys are stored.
"""
import json, logging, re
from pathlib import Path
from .config import Config

log = logging.getLogger("renderer-mcp")
_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
CHUNK = 1024 * 1024


class ArtifactStore:
    def __init__(self, cfg: Config, client=None):
        self.bucket_name = cfg.gcs_bucket; self._client = client; self._bucket = None

    @property
    def enabled(self) -> bool:
        return bool(self.bucket_name)

    def _b(self):
        if self._bucket is None:
            if self._client is None:
                from google.cloud import storage  # lazy: not needed for local-only runs
                self._client = storage.Client()
            self._bucket = self._client.bucket(self.bucket_name)
        return self._bucket

    @staticmethod
    def key(job_id: str, name: str) -> str:
        if not _JOB_ID.match(job_id) or not _NAME.match(name) or name.startswith("."):
            raise ValueError("bad job id or file name")
        return f"jobs/{job_id}/{name}"

    def upload_job(self, job_dir: Path, job_id: str, mp4_name: str) -> bool:
        """Upload the finished MP4 and meta.json. Never raises: a failed upload is logged and local serving still works."""
        if not self.enabled:
            return False
        try:
            self._b().blob(self.key(job_id, mp4_name)).upload_from_filename(str(job_dir / mp4_name), content_type="video/mp4")
            meta = job_dir / "meta.json"
            if meta.is_file():
                self._b().blob(self.key(job_id, "meta.json")).upload_from_filename(str(meta), content_type="application/json")
            log.info("job %s uploaded to gs://%s/jobs/%s/", job_id, self.bucket_name, job_id)
            return True
        except Exception as e:
            log.warning("job %s GCS upload failed: %s", job_id, type(e).__name__)
            return False

    def put_reuse(self, job_id: str, name: str, file: Path):
        self._b().blob(self.key(job_id, name)).upload_from_filename(
            str(file), content_type="application/zip", timeout=45)

    def get_reuse(self, job_id: str, name: str, limit: int):
        found = self.open_blob(job_id, name)
        if not found:
            return None
        blob, size = found
        if size is None or not 0 < size <= limit:
            return None
        return blob.download_as_bytes(timeout=45, if_generation_match=blob.generation)

    def selfcheck(self) -> None:
        """Startup probe (logged only): proves the client + service-account permissions work. Lists at most one object."""
        if not self.enabled:
            return
        try:
            list(self._client_obj().list_blobs(self.bucket_name, max_results=1))
            log.info("GCS self-check OK: bucket %s readable/listable", self.bucket_name)
        except Exception as e:
            log.error("GCS self-check FAILED for bucket %s: %s", self.bucket_name, type(e).__name__)

    def _client_obj(self):
        self._b(); return self._client

    def get_meta(self, job_id: str) -> dict | None:
        if not self.enabled:
            return None
        try:
            blob = self._b().blob(self.key(job_id, "meta.json"))
            return json.loads(blob.download_as_bytes()) if blob.exists() else None
        except Exception as e:
            log.warning("job %s GCS meta read failed: %s", job_id, type(e).__name__)
            return None

    def open_blob(self, job_id: str, name: str):
        """Return (blob, size) if the object exists, else None."""
        if not self.enabled:
            return None
        try:
            blob = self._b().get_blob(self.key(job_id, name))
        except Exception as e:
            log.warning("job %s GCS lookup failed: %s", job_id, type(e).__name__)
            return None
        return (blob, blob.size) if blob is not None else None

    @staticmethod
    def iter_blob(blob, start: int = 0, length: int | None = None):
        """Blocking generator of chunks (run it in a threadpool); keeps memory flat for large files.
        Optionally yields only `length` bytes starting at byte `start` (for Range requests)."""
        with blob.open("rb", chunk_size=CHUNK) as fh:
            yield from _iter_range(fh, start, length)

    @staticmethod
    def iter_file(path: Path, start: int = 0, length: int | None = None):
        with open(path, "rb") as fh:
            yield from _iter_range(fh, start, length)


def _iter_range(fh, start: int, length: int | None):
    if start:
        fh.seek(start)
    remaining = length
    while remaining is None or remaining > 0:
        b = fh.read(CHUNK if remaining is None else min(CHUNK, remaining))
        if not b:
            break
        if remaining is not None:
            remaining -= len(b)
        yield b
