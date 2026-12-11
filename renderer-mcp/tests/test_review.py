"""Offline unit tests: .venv/bin/python -m pytest tests/test_review.py -q   (no network, no ElevenLabs credits)"""
import json, shutil, sys
from pathlib import Path
import pytest
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import review as RV, script as S
from app.config import Config

LAY = """# Copper Tokens: Video Script

Alternate script for A. Sample Scholar, "Copper", Interpreter 99.

## Video Script

| # | Narration (spoken) | On-screen caption | Image |
| --- | --- | --- | --- |
| 1 | The historian argues that ten ingots in eighteen thirty-five are a token. | The historian argues / that ten ingots in 1835 / are a token. | Bright copper ingots, Wikimedia (`01 - Bright Copper.jpg`). |
| 2 | Hieratic (hy-er-AT-ik) script matters. | Hieratic script matters. | The article's first page, title and abstract (`02 - Article Title Page.png`). |
| 3 | Read the full article at interpreter foundation dot org. | Read the full article / at interpreterfoundation.org. | The article's first page, title and abstract (`10 - Article Title Page.png`). |

## Post Caption

Interpreting Interpreter: Copper Tokens

## Image Sources

- row 1: 01 - Bright Copper.jpg. https://commons.wikimedia.org/wiki/File:Example.jpg. Credit: Wikimedia Commons (public domain).
- row 3: 10 - Article Title Page.png. Article screenshot. Credit: Scholar, Interpreter 99 (article screenshot).
"""


def test_parse_lay_script():
    r = S.parse_lay_script(LAY)
    assert r["title"] == "Copper Tokens" and r["post_caption"] == "Interpreting Interpreter: Copper Tokens"
    assert [x["image_files"] for x in r["rows"]][0] == ["01 - Bright Copper.jpg"]
    assert r["rows"][0]["caption"] == "The historian argues that ten ingots in 1835 are a token."
    assert r["rows"][2]["caption"] == "Read the full article at interpreterfoundation.org."
    assert [x["title_page_cue"] for x in r["rows"]] == [False, True, True]
    assert any("title page" in w and "[2, 3]" in w for w in r["warnings"])        # title page on row 2, not only the last row
    assert "Wikimedia Commons (public domain)" in r["credits"]


@pytest.mark.parametrize("heading", [
    "# Copper Tokens: Video Script",                       # current label
    "# Copper Tokens: Lay Academic Script",                # older label, still accepted
    "# Copper Tokens: Video Script (Lay Academic Version)",
    "# Copper Tokens \u2013 Video Script",
    "# Copper Tokens - Lay Academic Script",
])
def test_parse_lay_script_accepts_video_script_and_legacy_titles(heading):
    md = LAY.replace("# Copper Tokens: Video Script", heading)
    r = S.parse_lay_script(md)
    assert r["title"] == "Copper Tokens"
    assert len(r["rows"]) == 3 and r["post_caption"] == "Interpreting Interpreter: Copper Tokens"


def test_parse_lay_script_keeps_video_script_inside_a_topic():
    md = LAY.replace("# Copper Tokens: Video Script", "# Video Scripting in Antiquity")
    assert S.parse_lay_script(md)["title"] == "Video Scripting in Antiquity"
    md = LAY.replace("# Copper Tokens: Video Script", "# Video Script")
    assert S.parse_lay_script(md)["title"] == "Video Script"


def test_every_row_title_page_is_flagged():
    md = LAY.replace("Bright copper ingots, Wikimedia (`01 - Bright Copper.jpg`)", "Article title page (`01 - Article Title Page.png`)")
    r = S.parse_lay_script(md)
    assert [x["title_page_cue"] for x in r["rows"]] == [True, True, True]


def test_numbers_and_compare():
    assert RV.norm_tokens("In 1803, the 34th (2,500)") == ["in", "eighteen", "oh", "three", "the", "thirtyfourth", "two", "thousand", "five", "hundred"]
    ok = RV.compare_transcript("In eighteen oh three, Ay-sul Smith read it.", "In 1803, Asael Smith read it.", ignore={"aysul"})
    assert ok["ok"] and ok["word_error_rate"] == 0
    bad = RV.compare_transcript("one two three four five six seven eight nine ten", "one two three four five six seven eight nine ten eleven twelve")
    assert not bad["ok"] and bad["differences"][0]["kind"] == "extra in audio"
    miss = RV.compare_transcript("alpha beta gamma delta " * 5, "alpha beta gamma delta " * 4)
    assert not miss["ok"] and miss["differences"][0]["kind"] == "missing from audio"


def test_variety_flags_repeated_title_page():
    h = {"a": 0, "b": 0xFFFF_FFFF_FFFF_FFFF >> 1, "c": 0x5555_5555_5555_5555}
    same = RV.image_variety([(f"row {i}", "a") for i in range(1, 9)], h)
    assert not same["ok"] and "8 shots" in same["problems"][0]
    ok = RV.image_variety([(f"row {i}", k) for i, k in enumerate("abcabc", 1)], h)
    assert ok["ok"] is False or ok["distinct_images"] == 3     # 3 pictures over 6 shots is borderline: only the count rule decides
    fine = RV.image_variety([("r1", "a"), ("r2", "b"), ("r3", "c")], h)
    assert fine["ok"]


def _fixture_image(pattern: str):
    folder = ROOT / "fixtures/benson/images"
    if not folder.is_dir():
        return None
    return next(folder.glob(pattern), None)


def test_fingerprint_treats_a_resized_copy_as_the_same_picture():
    """Same check as the Benson stills, using drawn images so a public checkout can run it."""
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (180, 320), (20, 40, 60))
    draw = ImageDraw.Draw(im)
    draw.rectangle((20, 40, 150, 200), fill=(210, 180, 40))
    draw.ellipse((40, 210, 140, 290), fill=(30, 90, 160))
    other = Image.new("RGB", (180, 320), (240, 240, 240))
    ImageDraw.Draw(other).rectangle((10, 10, 80, 300), fill=(180, 20, 20))

    def fp(img):
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return RV.fingerprint(buf.getvalue())

    assert bin(fp(im) ^ fp(im.resize((im.width // 2, im.height // 2)))).count("1") <= 5
    assert bin(fp(im) ^ fp(other)).count("1") > 5


def test_group_same_catches_resized_copy():
    from PIL import Image
    paine = _fixture_image("03 - Thomas Paine*.jpg")
    orrery = _fixture_image("04 - Orrery*.jpg")
    if paine is None or orrery is None:
        pytest.skip("Benson fixture images are local-only and are not in this checkout")
    im = Image.open(paine).convert("RGB")
    import io
    def fp(img):
        b = io.BytesIO(); img.save(b, "PNG"); return RV.fingerprint(b.getvalue())
    assert bin(fp(im) ^ fp(im.resize((im.width // 2, im.height // 2)))).count("1") <= 5
    other = Image.open(orrery).convert("RGB")
    assert bin(fp(im) ^ fp(other)).count("1") > 5


@pytest.fixture
def job(tmp_path):
    jobs = ROOT / ".test-jobs"
    saved = []
    if jobs.is_dir():
        saved = [p for p in jobs.iterdir() if (p / "meta.json").exists() and (p / "benson-sample-3row.mp4").exists()]
    if not saved:
        pytest.skip("a saved Benson render in .test-jobs is local-only and is not in this checkout")
    src = saved[0]
    cfg = Config.__new__(Config)
    object.__setattr__(cfg, "jobs_dir", tmp_path); object.__setattr__(cfg, "renderer_dir", ROOT / "renderer")
    shutil.copytree(src, tmp_path / src.name)
    return cfg, src.name


def test_run_review_with_fake_transcriber(job):
    cfg, jid = job
    ref = " ".join(json.loads(f.read_text())["sent"] for f in sorted((cfg.jobs_dir / jid / "tts").glob("r*.json")))
    res = RV.run_review(cfg, jid, "k", stt=lambda k, p: dict(text=ref.replace("Ay-sul", "Asael"), words=[], model="fake"))
    names = {c["item"] for c in res["checks"]}
    assert any(n.startswith("listen-through") for n in names) and any(n.startswith("video stream") for n in names)
    assert res["listen_through"]["performed"] and res["listen_through"]["word_error_rate"] == 0
    assert len(res["frames"]) >= 3 and res["image_variety"]["shots"] >= 3
    imgs = RV.images_for_reply(cfg, jid, 4)
    assert imgs[0][0].startswith("contact sheet") and all(b[:2] == b"\xff\xd8" for _, b in imgs)
    wrong = RV.run_review(cfg, jid, "k", stt=lambda k, p: dict(text="completely different words about nothing at all " * 8, words=[], model="fake"))
    assert not wrong["listen_through"]["ok"] and not wrong["passed"]


def test_missing_stt_permission_is_skipped_not_failed(job):
    cfg, jid = job
    def deny(k, p): raise PermissionError("speech_to_text")
    res = RV.run_review(cfg, jid, "k", stt=deny)
    assert res["listen_through"]["performed"] is False and "speech_to_text" in res["listen_through"]["skipped"]
    assert not any(c["item"].startswith("listen-through") for c in res["checks"])
