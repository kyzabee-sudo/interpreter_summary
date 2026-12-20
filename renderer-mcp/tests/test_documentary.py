"""Offline tests: python -m unittest discover -s tests -p test_documentary.py."""
import io
import unittest
from pathlib import Path

from PIL import Image
from pydantic import ValidationError

from app.documentary import Graphic, compose, materialize_package, BG, GOLD
from app.package import Package, Row, Shot

FONT = Path(__file__).resolve().parents[1] / "renderer" / "fonts" / "Montserrat-VariableFont_wght.ttf"


def comparison():
    return Graphic(kind="comparison", heading="Two approaches", items=[
        {"label": "Reason", "detail": "Evidence from nature"},
        {"label": "Revelation", "detail": "Claims of divine communication"},
    ])


class DocumentaryTests(unittest.TestCase):
    def test_graphics(self):
        timeline = Graphic(kind="timeline", heading="A short chronology", items=[
            {"label": "1776", "detail": "Common Sense"},
            {"label": "1794", "detail": "The Age of Reason"},
            {"label": "1803", "detail": "The reported incident"},
        ])
        source = Graphic(kind="source_highlight", heading="Sample text",
                         excerpt="This is a synthetic example.", highlight="synthetic",
                         attribution="Test fixture, not a historical quote")
        for g in (comparison(), timeline, source):
            with self.subTest(kind=g.kind):
                raw = compose(g, FONT)
                self.assertLess(len(raw), 2 * 2**20)
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                self.assertEqual(im.size, (1080, 1920))
                self.assertEqual(im.crop((0, 1200, 1080, 1920)).getextrema(),
                                 tuple((c, c) for c in BG))
                self.assertIn(GOLD, im.getdata())

    def test_classic_unchanged(self):
        pkg = Package(title="Classic", rows=[Row(narration="A test.", image="sample:test.png")])
        result, labels = materialize_package(pkg, FONT)
        self.assertIs(result, pkg)
        self.assertEqual(labels, {})

    def test_opt_in_and_copy(self):
        pkg = Package(title="Test", rows=[Row(narration="This is a test.",
                      graphic=comparison())])
        with self.assertRaises(ValueError):
            materialize_package(pkg, FONT)
        pkg.style = "documentary"
        pkg.rows[0].extra_shots = [Shot(at="a test", graphic=comparison())]
        result, labels = materialize_package(pkg, FONT)
        self.assertIsNone(pkg.rows[0].image)
        self.assertTrue(result.rows[0].image.startswith("data:image/png;base64,"))
        self.assertEqual(result.rows[0].motion, "static")
        self.assertEqual(result.rows[0].extra_shots[0].motion, "static")
        self.assertIn(result.rows[0].image, labels)

    def test_conflicting_sources(self):
        pkg = Package(style="documentary", title="Test", rows=[
            Row(narration="A test.", graphic=comparison(), image="sample:test.png")])
        with self.assertRaises(ValueError):
            materialize_package(pkg, FONT)

    def test_invalid_highlight(self):
        with self.assertRaises(ValidationError):
            Graphic(kind="source_highlight", heading="Test", excerpt="One two three",
                    highlight="missing", attribution="Test")
        with self.assertRaises(ValidationError):
            Graphic(kind="source_highlight", heading="Test", excerpt="One two three",
                    highlight="tw", attribution="Test")


if __name__ == "__main__":
    unittest.main()
