# Benson fixture

`project.json`, `script.json`, and `rep.json` in this directory are the saved Benson project (“A Skeptic among Visionaries”, Interpreter 70.12). They are the only fixture files committed here.

These directories are intentionally not in git:

- `images/` — Church artwork and the other stills for the reel
- `tts_xai/` — saved xAI “leo” voiceover (`rNN.mp3` and `rNN.json`)
- `tts_daniel/` — saved ElevenLabs Daniel clips, same layout

`render_benson_row_one` and the row-one test (`tests/e2e_client.py`; `tests/remote_check.py` against a live server) need them on disk. The server looks for the `images/` directory plus `r01.mp3` and `r01.json` in the audio directory selected by `FIXTURE_AUDIO` (`tts_xai` by default, or `tts_daniel`). Supply that tree locally, or bake it into the image at build time. A checkout of this public repository does not include it, so a Docker build from this tree alone cannot render row one.

The deployed Cloud Run image was built from a copy of this folder that has `images/`, `tts_xai/`, and `tts_daniel/`.
