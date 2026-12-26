"""Private, recoverable Neon draft jobs. No provider retry or automatic recovery.

The caller chooses a random UUIDv4 before the paid request. An immutable claim
is created before generation, and an immutable result is persisted before it is
reported as done. A lost reply can be polled using the same ID. A killed worker
leaves an ambiguous claim, never a reason to automatically bill again.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import drafting as D
from .config import Config
from .storage import ArtifactStore

LOG = logging.getLogger("renderer-mcp.draft_jobs")
RETENTION_SECONDS = 7 * 86400
LEGACY_STALE_SECONDS = 300  # older claim format
STALE_SECONDS = D.PROVIDER_TIMEOUT_SECONDS + 120  # allow result persistence after provider deadline
MAX_RECORD_BYTES = 512 * 1024


def normalize_id(value: str) -> str:
    try:
        u = uuid.UUID(value)
        if u.version != 4 or value not in (u.hex, str(u)):
            raise ValueError()
        return u.hex
    except (ValueError, TypeError, AttributeError):
        raise D.DraftError("Use a fresh random UUIDv4 as request_id; keep it for status and recovery.") from None


class Records:
    """Create-only JSON records in the existing private jobs/ lifecycle prefix.

    Only the MCP status tool reads these names; the draft- prefixed object path
    cannot be addressed by the MP4 download route. No source text or keys are retained.
    GCS is authoritative when configured; errors never fall back to local disk.
    """

    def __init__(self, cfg: Config, store: ArtifactStore):
        self.root = cfg.jobs_dir / "draft-jobs"
        self.store = store
        self.local_allowed = cfg.allow_no_auth and not cfg.auth_token and not cfg.oauth_enabled

    def _key(self, job_id: str, name: str) -> str:
        if name not in ("claim", "result"):
            raise ValueError("invalid draft record name")
        return f"jobs/draft-{normalize_id(job_id)}/{name}.json"

    def _path(self, job_id: str, name: str) -> Path:
        return self.root / normalize_id(job_id) / f"{name}.json"

    def read(self, job_id: str, name: str) -> dict | None:
        if self.store.enabled:
            blob = self.store._b().get_blob(self._key(job_id, name), timeout=10, retry=None)
            if blob is None:
                return None
            if blob.size is None or not 0 < blob.size <= MAX_RECORD_BYTES:
                raise ValueError("invalid draft record size")
            raw = blob.download_as_bytes(if_generation_match=blob.generation, timeout=10, retry=None)
        else:
            if not self.local_allowed:
                raise ValueError("private durable storage is required")
            try:
                with self._path(job_id, name).open("rb") as fh:
                    raw = fh.read(MAX_RECORD_BYTES + 1)
            except FileNotFoundError:
                return None
        if not 0 < len(raw) <= MAX_RECORD_BYTES:
            raise ValueError("invalid draft record size")
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("invalid draft record")
        return obj

    def create(self, job_id: str, name: str, obj: dict) -> bool:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > MAX_RECORD_BYTES:
            raise ValueError("draft record too large")
        if self.store.enabled:
            from google.api_core.exceptions import PreconditionFailed
            blob = self.store._b().blob(self._key(job_id, name))
            try:
                # Generation zero is atomic across instances and deploys. Disable
                # retries so an uncertain claim cannot accidentally start work.
                blob.upload_from_string(raw, content_type="application/json",
                                        if_generation_match=0, timeout=10, retry=None)
                return True
            except PreconditionFailed:
                return False
        if not self.local_allowed:
            raise ValueError("private durable storage is required")
        path = self._path(job_id, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Publish a complete file atomically, and never replace another claim.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fh:
            temp = Path(fh.name)
            try:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
                os.link(temp, path)
                return True
            except FileExistsError:
                return False
            finally:
                temp.unlink(missing_ok=True)


class DraftJobs:
    def __init__(self, cfg: Config, store: ArtifactStore, draft_cfg: D.DraftConfig, secret: bytes, *, records=None):
        self.cfg = draft_cfg
        self.records = records or Records(cfg, store)
        self.secret = secret
        self._lock = threading.Lock()
        self._busy = False

    def _fingerprint(self, spec: D.DraftInput) -> str:
        payload = spec.model_dump(mode="json", exclude={"source_approved"})
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hmac.new(self.secret, b"draft-request-v1\0" + canonical.encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _record_time(claim: dict) -> float:
        created = claim.get("created")
        if claim.get("version") != 1 or type(created) not in (int, float) or not 0 < created <= time.time() + 60:
            raise ValueError("invalid draft claim")
        return created

    def _read(self, job_id: str, name: str) -> dict | None:
        try:
            return self.records.read(job_id, name)
        except Exception as exc:
            LOG.warning("draft record read failed job=%s type=%s", job_id, type(exc).__name__)
            raise D.DraftError("Draft status storage unavailable; do not repeat the paid request. Check the same ID later.") from None

    def _status(self, job_id: str, claim: dict | None) -> dict:
        base = {"job_id": job_id}
        if claim is None:
            return dict(base, state="not_found", next_step="No stored claim was found. If the start response was interrupted, recheck this ID before considering a retry.")
        try:
            age = max(0, time.time() - self._record_time(claim))
        except ValueError:
            raise D.DraftError("Draft claim could not be verified; do not repeat the paid request.") from None
        if age >= RETENTION_SECONDS:
            return dict(base, state="expired", next_step="Result retention expired; no automatic retry. Obtain new approval for any new paid draft.")
        result = self._read(job_id, "result")
        if result is not None:
            if result.get("state") not in ("done", "failed") or result.get("job_id") != job_id:
                raise D.DraftError("Stored draft result could not be verified; do not repeat the paid request.")
            return result
        deadline = claim.get("stale_after_seconds", LEGACY_STALE_SECONDS)
        if type(deadline) is not int or not LEGACY_STALE_SECONDS <= deadline <= STALE_SECONDS:
            raise D.DraftError("Draft claim deadline could not be verified; do not repeat the paid request.")
        if age >= deadline:
            return dict(base, state="unknown", elapsed_seconds=round(age),
                        next_step="No durable result arrived. Provider work or billing may have occurred; investigate before requesting a new approved draft. This job will not restart automatically.")
        return dict(base, state="running", elapsed_seconds=round(age),
                    next_step="Call draft_job_status with this job_id (wait_seconds=45) until done. Do not call draft_script again.")

    def status(self, job_id: str) -> dict:
        job_id = normalize_id(job_id)
        return self._status(job_id, self._read(job_id, "claim"))

    def start(self, spec: D.DraftInput, request_id: str) -> dict:
        if not spec.source_approved:
            raise D.DraftError("Ask the user to approve sending the article text and optional voice sample to Google for this paid draft.")
        job_id = normalize_id(request_id)
        fingerprint = self._fingerprint(spec)
        with self._lock:
            claim = self._read(job_id, "claim")
            if claim is not None:
                return self._existing(job_id, claim, fingerprint)
            state = self.cfg.readiness()
            if state != "ready":
                raise D.DraftError(f"Script drafting is not ready ({state}); no provider request was made.")
            if self._busy:
                raise D.DraftError("Another script draft is running. No new provider call was made; wait and check its status first.")
            claim = {"version": 1, "created": time.time(), "fingerprint": fingerprint,
                     "requested_model": self.cfg.model, "reasoning_effort": self.cfg.reasoning_effort,
                     "max_output_tokens": self.cfg.max_output_tokens, "prompt_version": D.PROMPT_VERSION,
                     "stale_after_seconds": STALE_SECONDS}
            try:
                won = self.records.create(job_id, "claim", claim)
            except Exception as exc:
                LOG.warning("draft claim creation failed job=%s type=%s", job_id, type(exc).__name__)
                raise D.DraftError("Could not confirm a durable draft claim; no provider request was started by this call. Check this same ID; do not create a new one.") from None
            if not won:
                existing = self._read(job_id, "claim")
                if existing is None:
                    raise D.DraftError("Draft claim could not be verified; check this ID later, do not retry with a new one.")
                return self._existing(job_id, existing, fingerprint)
            self._busy = True
            try:
                threading.Thread(target=self._run, args=(job_id, spec), daemon=True).start()
            except Exception:
                self._busy = False
                # The claim remains; no automatic retry or ambiguous reuse.
                raise D.DraftError("Draft could not start; check the claimed ID. No automatic retry.") from None
        return {"job_id": job_id, "state": "queued", "next_step": "Call draft_job_status with this job_id (wait_seconds=45) until done. Do not submit again or render without separate approval."}

    def _existing(self, job_id: str, claim: dict, fingerprint: str) -> dict:
        prior = claim.get("fingerprint")
        if not isinstance(prior, str) or not hmac.compare_digest(prior, fingerprint):
            raise D.DraftError("That request ID is already claimed for a different request. No new provider call was made.")
        return self._status(job_id, claim)

    def _run(self, job_id: str, spec: D.DraftInput):
        try:
            LOG.info("draft job=%s started requested_model=%s", job_id, self.cfg.model)
            try:
                draft = asyncio.run(D.generate(spec, self.cfg))
                result = {"job_id": job_id, "state": "done", "finished": time.time(), "result": draft}
            except D.DraftError as exc:
                # D.generate uses only known, sanitized diagnostics.
                result = {"job_id": job_id, "state": "failed", "finished": time.time(), "error": str(exc),
                          "next_step": "No automatic retry; review the error and obtain new approval before any new paid request."}
            except Exception as exc:
                LOG.warning("draft worker failed job=%s type=%s", job_id, type(exc).__name__)
                result = {"job_id": job_id, "state": "failed", "finished": time.time(),
                          "error": "Unexpected draft worker error; provider work or billing may have occurred. No automatic retry."}
            # Retry only the idempotent result write (never generation). Even a
            # lost write acknowledgment cannot overwrite the existing result.
            for attempt in range(3):
                try:
                    if self.records.create(job_id, "result", result):
                        usage = result.get("result", {}).get("usage", {})
                        LOG.info("draft job=%s state=%s persisted input_tokens=%s output_tokens=%s thinking_tokens=%s total_tokens=%s",
                                 job_id, result["state"], usage.get("input_tokens"), usage.get("output_tokens"),
                                 usage.get("thinking_tokens"), usage.get("total_tokens"))
                    else:
                        LOG.info("draft job=%s result already exists", job_id)
                    break
                except Exception as exc:
                    LOG.warning("draft result persistence failed job=%s attempt=%s type=%s",
                                job_id, attempt + 1, type(exc).__name__)
                    if attempt < 2:
                        time.sleep(.1 * (attempt + 1))
            # A permanent write failure never reports false success. The claim
            # prevents a second provider call; status eventually becomes unknown.
        finally:
            with self._lock:
                self._busy = False
