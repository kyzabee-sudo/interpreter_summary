# tools/video — faceless narrated short-video renderer

Turns a script table + numbered images + per-row TTS clips into a 1080×1920, 30 fps narrated short with
burned-in captions, the Interpreter logo bottom-right, and a dark-teal end card. It is a generic port of the
Benson v5 renderer (`render_v5.py`); everything article-specific lives in a project JSON.

## One-command setup (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File tools\video\setup.ps1
```

Creates `tools\video\.venv` and installs Pillow, numpy and requests. ffmpeg is not pip-installable: install it once
with `winget install --id Gyan.FFmpeg -e` (open a new terminal afterwards), or unzip a gyan.dev build and either add
its `bin` to PATH or set `FFMPEG_DIR` to that folder. Fonts (OFL) and the logo are bundled here.

Inside the Codex sandbox you cannot write outside the repo: put the venv and all outputs under `work/`
(gitignored), e.g. `python -m venv work\venv` and `--out work\<task>\out`.

## Run

```powershell
$py = "tools\video\.venv\Scripts\python.exe"
& $py tools\video\render.py <inputs>\project.json --out <outdir> --dry        # timeline only
& $py tools\video\render.py <inputs>\project.json --out <outdir> --preview    # start/mid/end stills of every shot
& $py tools\video\render.py <inputs>\project.json --out <outdir>              # full render (+ narration master + mux)
& $py tools\video\check.py  <inputs>\project.json --out <outdir> [--ref-timeline ...] [--ref-frames ...] [--ref-duration s]
```

Outputs in `<outdir>`: `<output_name>.mp4`, `<output_name> - caption.txt` (post caption), `timeline.json`,
`narr.m4a`, `parts/`, and from check.py `check/report.md`, `check/report.json`, `check/contact.jpg`,
`check/frames/`, `check/compare/`.

## Inputs (project folder)

| File | What |
|---|---|
| `project.json` | Scenes, cards, title, credits, caption no-break names, settings (see below). Paths are relative to it. |
| `script.json` | List of rows; each row is a list of caption chunks (≤ ~7 words). Joined, a row is the narration. |
| `tts/rNN.mp3` + `tts/rNN.json` | One clip per row with xAI word timestamps (`text`, `rep`, `ts.graph_chars`, `ts.graph_times`). |
| `images/` | `NN - Short Desc.ext` files (+ any pre-cropped helpers). |
| `rep.json` | Article-specific voiceover replacements (years, author name). Merged over `pronunciation/lds_bible.json` by `tts_xai.py`. |

### project.json

```json
{
 "output_name": "70_12 (Nov26) Benson - Lay Academic - v6",
 "post_caption": "Interpreting Interpreter: <Title>",
 "script": "script.json", "tts_dir": "tts", "images_dir": "images",
 "title": ["<Article title>"], "url": "interpreterfoundation.org", "series_line": "Interpreting Interpreter",
 "credits": ["Images: ...;", "..."],
 "nobreak": ["Longer Name’s", "Longer Name", "..."],
 "merge_captions": [["chunk a", "chunk b"]],
 "cards": {"KEY": {"text": "exact wording", "attr": "source line", "head": "optional heading"}},
 "settings": {"logo": "path/to/logo.png"},
 "scenes": [
  {"row": 1, "source": {"type": "cover", "image": "01 - X.jpg", "cx": 0.5, "cy": 0.5}, "move": "zoom_in", "label": "..."},
  {"row": 1, "at": "word or phrase", "source": "KEY", "move": "text_zoom", "hard": true, "label": "..."},
  {"row": 4, "source": {"type": "hpan", "image": "wide.jpg"}, "move": "pan_right", "x0": 550, "label": "..."}
 ]
}
```

- A scene starts at its row start, or `lead_in` (0.12 s) before the first word of `at` in that row; it ends where the next one starts.
  The last scene ends 0.4 s after the last word; the 3 s end card follows.
- `source.type`: `cover` (full-bleed 9:16 cover crop; optional `cx`,`cy`,`box`), `cover_label` (legacy alias for `cover`; its old label is no longer drawn), `hpan` / `vpan` (scaled to frame height/width so there is room to pan), or a card key
  (dark-teal large-type quote/excerpt card). Dark teal is only for cards and the end card.
- `move`: `zoom_in`, `zoom_out` (0.012/s), `text_zoom` (0.006/s, cards), `static`, `pan_left|right|up|down` (24 px/s on the
  1350-wide working canvas ≈ 19 px/s output). Exactly one move per shot, linear, no easing; the renderer refuses any
  path that would hit an image edge. `hard: true` = hard cut in (otherwise 0.35 s cross-dissolve).
- Any default in `render.py` `DEFAULTS` can be overridden in `settings` (rates, caption y, logo size/position, CRF...).

## Rules this tool enforces or checks (from the saved video skill)

Full-frame 9:16 images, no paper/parchment, one steady linear pan or zoom per shot, uniform rates, dark teal only for
quote cards/excerpts/charts/end card, logo ~150 px at the very bottom-right (36 px margin, bottom edge y 1770) with a
shadow, captions bold uppercase in a near-opaque box at y ≈ 1275, ≤ 2 lines, ≥ 60 px margins, ≥ 1 s, never splitting
listed names, captions word-for-word with the narration, narration mastered to −14 LUFS / ≤ −1 dBTP, 48 kHz stereo AAC
160k, H.264 CRF 20, 30 fps, faststart. Lay-academic: no title card, no author credit, outro to interpreterfoundation.org.
`check.py` cannot hear audio — pronunciation and flow still need Kyler's listen.

## Voiceover (TTS)

`tts_xai.py` makes the per-row clips with xAI TTS (voice `leo`), reading `XAI_API_KEY` from the environment or a
local `tools/video/.env` (gitignored; copy `.env.example`). **Not approved yet** — Kyler has not OK'd using the xAI
key for voiceover, so reuse existing `tts/` folders until he does. Never print or commit the key.
Pronunciation: `pronunciation/lds_bible.json` (IPA) and `pronunciation/SPOKEN_FORMS.md` (years, ordinals, abbreviations).

## ElevenLabs voiceover (trial, Nov 20 2026)

`tts_elevenlabs.py` is a drop-in alternative to `tts_xai.py` (same `rNN.mp3` + `rNN.json` output, so render.py/check.py
are unchanged). Key: `ELEVENLABS_API_KEY` in the environment or `tools/video/.env` (never committed). Names that
`lds_bible.json` gives as IPA are sent as one-token phonetic respellings from `pronunciation/elevenlabs_respell.json`
(or a project `rep_elevenlabs.json`), because eleven_v4 takes no inline IPA. Rows are stitched with previous/next text.

```powershell
& $py tools\video\tts_elevenlabs.py <inputs> --dry                                   # show the text sent + character count
& $py tools\video\tts_elevenlabs.py <inputs> --voice onwK4e9ZLuTAKqWW03F9 --tts-dir tts_A   # Daniel
```

Credits ≈ 1 per character sent (previous/next context is not billed). `render.py --audio-only` re-masters narration and
re-muxes onto an existing `video_silent.mp4` without re-rendering frames.

The narration caption box is centered at y=1347 in the 1080×1920 default layout. Image-note labels do not render; older `cover_label` sources are treated as ordinary full-bleed covers with the same crop. Editorial image notes belong in the accompanying script.
