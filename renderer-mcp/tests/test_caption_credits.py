"""Regression tests (offline): caption lines never dangle on a small word; the article title page is never "rights unverified".
   .venv/bin/python -m pytest tests/test_caption_credits.py -q"""
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "renderer"))
import render as R
from PIL import Image, ImageDraw
from app import package as P
from app.credits import OWN_CREDIT, normalize_credits
from app.script import parse_lay_script


def _measure():
    d = ImageDraw.Draw(Image.new("RGBA", (1, 1))); f = R.mont(56)
    return lambda t: d.textlength(t, font=f)


SMALL = "a an the and or but at by for from in of on to with".split()


@pytest.mark.parametrize("text", [
    "HE LOOKED AT THE HILLS AND WALKED ON TO JERUSALEM",
    "THEY WAITED AT THE GATE FOR NEWS FROM HOME",
    "A MAN OF GREAT FAITH AND COURAGE ARRIVED BY NIGHT",
    "THE RECORD WAS WRITTEN BY MORONI IN THE LAND OF PROMISE",
    "LEHI TOOK HIS FAMILY INTO THE WILDERNESS WITH FAITH",
])
def test_split_never_dangles_on_small_word(text):
    ws = text.split(); m = _measure()
    lines, _ = R.split_caption(ws, m, 880)
    assert len(lines) == 2 and " ".join(lines) == text
    assert not R.ends_on_small_word(lines[0]), lines


def test_synthetic_measure_split():
    """Sanity: with a synthetic narrow measure the split still keeps AT with the following words."""
    ws = "SHE STOOD AT THE WINDOW".split()
    lines, _ = R.split_caption(ws, lambda t: len(t) * 40, 880)
    assert lines[0].split()[-1] not in {w.upper() for w in SMALL}


def test_dangling_only_as_last_resort_and_check_helper():
    assert R.ends_on_small_word("WALKED TO,") and R.ends_on_small_word("AND") and R.ends_on_small_word("“OF”")
    assert not R.ends_on_small_word("THE RECORD") and not R.ends_on_small_word("")
    lines, fits = R.split_caption(["THE", "OF"], lambda t: len(t), 880)   # only one possible split, it dangles
    assert lines == ["THE", "OF"] and fits is False
    assert all(R.is_small_word(w) for w in SMALL)


def test_hard_width_prefers_in_frame_non_dangling_split():
    ws = "WRITTEN AT JERUSALEM".split()
    lines, fits = R.split_caption(ws, lambda t: len(t) * 50, 300, hard_w=1000)   # nothing fits mw, 'WRITTEN AT' dangles
    assert lines == ["WRITTEN", "AT JERUSALEM"] and fits is False


def test_render_caption_image_has_no_dangling_line():
    pr = R.Project.__new__(R.Project)
    pr.c = dict(R.DEFAULTS); pr.nobreak = []; pr._capc = {}
    for txt in ["He looked at the hills and", "They waited at the gate for news", "A man of great faith and courage"]:
        _, lines = R.Project.capimg(pr, txt)
        assert len(lines) <= 2 and not any(R.ends_on_small_word(x) for x in lines[:-1]), lines


@pytest.mark.parametrize("credit", [
    "Article title page (rights unverified)",
    "Interpreter article title page: unverified rights",
    "The Interpreter Foundation title page, rights not verified",
])
def test_title_page_credit_is_never_unverified(credit):
    out = normalize_credits("Wikimedia Commons (public domain); " + credit)
    assert out == "Wikimedia Commons (public domain); " + OWN_CREDIT
    assert "unverified" not in out.lower() and "not verified" not in out.lower()


def test_other_unverified_credits_untouched_and_dedupe():
    assert normalize_credits("Some blog photo (rights unverified)") == "Some blog photo (rights unverified)"
    assert normalize_credits(f"{OWN_CREDIT}; {OWN_CREDIT}") == OWN_CREDIT


def test_parse_script_credits_for_title_page_row():
    md = ("# Copper Tokens: Video Script\n\n| # | Narration (spoken) | On-screen caption | Image |\n| --- | --- | --- | --- |\n"
          "| 1 | Hello there. | | `10 - Article Title Page.png` |\n\n## Image Sources\n\n"
          "- row 1: 10 - Article Title Page.png. Article title page. Credit: Interpreter article title page (rights unverified).\n"
          "- row 2: 11 - Boat.jpg. https://commons.wikimedia.org/wiki/File:Boat.jpg. Credit: Wikimedia Commons (public domain).\n"
          "- row 3: 12 - Article Title Page.png. Article title page.\n")
    cr = parse_lay_script(md)["credits"]
    assert cr == f"{OWN_CREDIT}; Wikimedia Commons (public domain)"
    assert "unverified" not in cr.lower()


def test_book_title_page_from_other_source_is_not_claimed():
    md = ("# T: Video Script\n\n| # | Narration | Caption | Image |\n| - | - | - | - |\n| 1 | Hi. | | x |\n\n## Image Sources\n\n"
          "- row 1: Title page of the 1830 Book of Mormon. Credit: Unknown archive (rights unverified).\n")
    assert "Interpreter Foundation" not in parse_lay_script(md)["credits"]


def _cap(txt, **settings):
    pr = R.Project.__new__(R.Project)
    pr.c = dict(R.DEFAULTS, **settings); pr.nobreak = []; pr._capc = {}
    return R.Project.capimg(pr, txt)


def test_wicke_url_caption_does_not_leave_at_alone_on_line_one():
    """Regression (Wicke render): 'at interpreterfoundation.org.' only fits on one line below 48 px, so the old code
    produced 'AT' / 'INTERPRETERFOUNDATION.ORG.' (dangling small word on line 1)."""
    im, lines = _cap("at interpreterfoundation.org.")
    assert lines == ["AT INTERPRETERFOUNDATION.ORG."], lines
    assert (R.W - im.width) // 2 >= 60   # side margins still respected
    # with the rescue disabled (old behaviour) it dangles, proving the test exercises the fix
    _, old = _cap("at interpreterfoundation.org.", caption_font_floor=48)
    assert R.ends_on_small_word(old[0])


def test_normal_caption_font_unchanged():
    im, lines = _cap("He looked at the hills")
    assert lines == ["HE LOOKED AT THE HILLS"] and im.height == int(64 * 1.25) + 36
