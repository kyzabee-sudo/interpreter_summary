
# Staging: visual-only rerenders

The `VISUAL_REUSE_ENABLED=1` environment switch is off by default. Enable it
only in the isolated staging test while evaluating this feature. No Gemini,
ElevenLabs credential, or production storage access is needed for the smoke
test. With staging's own `GCS_BUCKET`, the private bundle persists alongside
the output and follows the same bucket retention. Without GCS, it remains
available only while the staging worker has the completed local job.

1. Complete a baseline staging render with existing audio. For a smoke test,
   use a generated 1.5-second tone encoded as MP3 plus a synthetic image (the
   offline MCP test generates both inline; no network or paid calls).
2. Confirm `render_job_status` returns `visual_reuse_available: true`.
3. Call `stage_visual_revision` with `revision.source_job_id` and exactly one
   replacement visual-only row per original row. Rows may use image/quote,
   motion, and phrase-cued extra shots. Review the picture sheet, then approve
   and call `start_render` with the new staged job ID. No second model call.
4. Check `render_job_status` for the original `visual_source_job_id`, zero
   voice characters, identical duration, and a finished private MP4. The
   worker verifies caption timing and the original encoded audio before
   releasing the result. Inspect actual screen coverage, caption readability,
   and pan fallback warnings. The public tool does not accept custom lineage
   animations or per-shot easing.

Old finished jobs only contain the final MP4 and metadata; a completed MP4,
audio-only attachment, or historical cache-hit count is not an exact alignment
bundle. This path refuses before any new job is staged if the private bundle
is missing. It does not attempt production access, synthesize missing rows,
estimate caption timing, or import user-specified paths or archives.

Offline regression: `python -m pytest tests/test_visual_reuse.py -q`.

