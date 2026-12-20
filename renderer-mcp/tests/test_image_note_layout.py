"""Image notes stay in the script; the default layout leaves room below captions."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path[:0] = [str(Path(__file__).resolve().parent.parent),
               str(Path(__file__).resolve().parent.parent / "renderer")]

from PIL import Image, ImageChops
import render as R
from app import package as P
from app.script import handout_markdown, parse_lay_script


def test_legacy_cover_label_is_clean_full_bleed(tmp_path):
    asset = tmp_path / "sample.png"
    Image.new("RGB", (270, 480), (42, 62, 82)).save(asset)
    project = R.Project.__new__(R.Project)
    project.dir = str(tmp_path)
    project.images_dir = str(tmp_path)
    project.c = dict(R.DEFAULTS)
    source = {"image": asset.name, "box": [0, 0, 1, 1]}
    clean = project.make_source(dict(source, type="cover"))
    old = project.make_source(dict(source, type="cover_label", label="Not the quoted passage."))
    assert clean.size == (R.BW, R.BH)
    assert ImageChops.difference(clean, old).getbbox() is None


def test_caption_default_moves_down_without_overlay_collision():
    project = R.Project.__new__(R.Project)
    project.c = dict(R.DEFAULTS)
    project.ENDSTART = 10
    project.scenes = [{"start": 0, "end": 10, "hard": False}]
    project.frame = lambda *args: Image.new("RGB", (R.W, R.H))
    project.stamp_logo = lambda frame: None
    project.caps = [(0.3, 2.0, "example")]
    project.capimg = lambda text: (Image.new("RGBA", (400, 196), "white"), [])
    frame = project.compose(1, {0: None})
    assert frame.getbbox() == (340, 1249, 740, 1445)
    assert frame.getbbox()[3] < R.DEFAULTS["logo_bottom"] - R.DEFAULTS["logo_size"]
    assert project.compose(0.1, {0: None}).getbbox() is None


def test_image_notes_are_in_approval_script_not_render_project(tmp_path):
    image_note = "Context manuscript, not a photograph of the quoted passage."
    shot_note = "Reproduction, not the original."
    row = P.Row(narration="Look at the page.", image="file:image.jpg", image_note=image_note,
                extra_shots=[P.Shot(at="the page", image="file:second.jpg", image_note=shot_note)])
    cfg = SimpleNamespace(renderer_dir=tmp_path)
    meta = {"title": "Example", "rows": 1, "words": 4, "tts_chars": 17, "credit_lines": ["Archive credit"]}
    rows = [{"row": row, "i": 1, "narration": row.narration, "caption": row.narration}]
    refs = {"file:image.jpg": {"name": "image.jpg"}, "file:second.jpg": {"name": "second.jpg"}}
    v = dict(job=tmp_path, meta=meta, rows=rows, refs=refs, pkg=P.Package(title="Example", rows=[row]))
    handout = handout_markdown(meta, rows, refs)
    assert f"Row 1, shot 1: {image_note}" in handout
    assert f"Row 1, shot 2: {shot_note}" in handout
    assert "## Image notes for the video description" in handout
    project = P.build_project(cfg, v, set()).read_text()
    assert image_note not in project and shot_note not in project
    assert json.loads(project)["credits"] == ["Archive credit"]
    assert P.VisualRow(image="file:second.jpg", image_note=shot_note).image_note == shot_note


def test_parser_keeps_image_notes_and_source_details():
    md = """# Example: Video Script

| # | Narration | Caption | Image Notes | Image |
| --- | --- | --- | --- | --- |
| 1 | Look at the page. | | Context only. | `page.jpg` |

## Image Sources
- Row 1: Archive object 123. Credit: Example Library.

## Other
Not an image source.
"""
    out = parse_lay_script(md)
    assert out["rows"][0]["image_note"] == "Context only."
    assert out["rows"][0]["image_files"] == ["page.jpg"]
    assert out["credits"] == "Example Library"
    assert out["image_sources"] == "- Row 1: Archive object 123. Credit: Example Library."
