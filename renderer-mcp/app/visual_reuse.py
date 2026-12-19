
"""Private, environment-local visual-reuse artifacts. Never accepts caller paths or cloud locations."""
import hashlib
import io
import json
import logging
import re
import subprocess
import zipfile

log = logging.getLogger(__name__)
NAME = "visual-reuse-v1.zip"
MAX_BYTES = 64 * 1024 * 1024
LOCAL_AUDIO = "reuse-narr.m4a"
TIMING_FIELDS = ("total", "speech_end", "endcard_start", "rows", "caps", "exact_caps")
UNAVAILABLE = "No exact reuse archive is available for that completed job in this environment. No speech or render was started."


def fingerprint(timeline):
    return hashlib.sha256(json.dumps({k: timeline[k] for k in TIMING_FIELDS},
                                     ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def audio_hash(path):
    # Hash the actual AAC packets in file order, not the MP4 container or source-row MP3.
    return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
                                    "-c:a", "copy", "-f", "hash", "-hash", "sha256", "-"],
                                   text=True, timeout=60).strip()


def files_for(rows):
    return [f"tts/r{i:02d}.{ext}" for i in range(1, rows + 1) for ext in ("mp3", "json")]


def save(job, store, meta, pkg, rows, timeline, final, mastered):
    try:
        manifest = {
            "version": 1,
            "job_id": meta["job_id"],
            "settings": pkg.model_dump(exclude={"rows", "pronunciations", "slug", "allow_repeated_images"}),
            "rows": [{"narration": r["narration"], "caption": r["caption"]} for r in rows],
            "timing": fingerprint(timeline),
            "aac": audio_hash(final),
        }
        if not manifest["aac"].startswith("SHA256="):
            raise ValueError("missing AAC hash")
        names = files_for(len(rows))
        # The fixed, server-generated set never contains arbitrary paths, URLs, or credentials.
        if sum((job / n).stat().st_size for n in names) + mastered.stat().st_size >= MAX_BYTES - 256_000:
            return False
        output = job / NAME
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as z:
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            for n in names:
                z.write(job / n, n)
            z.write(mastered, LOCAL_AUDIO)
        if store and store.enabled:
            store.put_reuse(meta["job_id"], NAME, output)
        return True
    except Exception as e:
        log.warning("visual reuse archive unavailable for %s: %s", meta["job_id"], type(e).__name__)
        return False


def load(cfg, store, job_id):
    try:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError
        job = cfg.jobs_dir / job_id
        # Completion metadata is written only after final render validation.
        if (job / "meta.json").is_file() and (job / NAME).is_file():
            local = job / NAME
            if not 0 < local.stat().st_size <= MAX_BYTES:
                raise ValueError
            data = local.read_bytes()
        elif store and store.enabled and store.get_meta(job_id):
            data = store.get_reuse(job_id, NAME, MAX_BYTES)
        else:
            data = None
        if not data or len(data) > MAX_BYTES:
            raise ValueError
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            entries = z.infolist()
            if (len(entries) > 42 or len({e.filename for e in entries}) != len(entries)
                    or sum(e.file_size for e in entries) > MAX_BYTES
                    or z.getinfo("manifest.json").file_size > 128_000):
                raise ValueError
            m = json.loads(z.read("manifest.json"))
            count = len(m["rows"])
            if (m["version"] != 1 or m["job_id"] != job_id or not 1 <= count <= 20
                    or not m["timing"] or not m["aac"].startswith("SHA256=")):
                raise ValueError
            expected = files_for(count) + [LOCAL_AUDIO]
            if {e.filename for e in entries} != set(expected) | {"manifest.json"}:
                raise ValueError
            assets = {n: z.read(n) for n in expected}
            if not all(assets.values()):
                raise ValueError
        return m, assets
    except Exception as e:
        log.info("visual reuse source unavailable %s: %s", job_id, type(e).__name__)
        raise ValueError(UNAVAILABLE) from None


def restore(job, assets):
    for n, bytes_ in assets.items():
        # assets contains only the fixed allowlist produced by load().
        (job / n).write_bytes(bytes_)

