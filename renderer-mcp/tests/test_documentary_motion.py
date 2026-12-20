import importlib.util
from pathlib import Path
import unittest
from PIL import Image
from app.documentary import Animation, BG, Graphic, compose

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "renderer/fonts/Montserrat-VariableFont_wght.ttf"
spec = importlib.util.spec_from_file_location("reel_motion_test", ROOT / "renderer/render.py")
render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render)


class DocumentaryMotion(unittest.TestCase):
    def test_schema_rejects_half_emphasis(self):
        with self.assertRaises(ValueError):
            Animation(reveal_at="Paine", emphasis="Reason")

    def test_timeline_stays_static(self):
        with self.assertRaises(ValueError):
            Graphic(kind="timeline", heading="Timeline", items=[
                {"label": "One", "detail": "First"}, {"label": "Two", "detail": "Second"}],
                animation={"reveal_at": "second"})

    def test_cue_states_and_caption_lane(self):
        import io
        art = Graphic(kind="comparison", heading="A book enters the Smith home",
                      items=[{"label": "Asael Smith", "detail": "Hands the book to his son"},
                             {"label": "Thomas Paine", "detail": "Author of the book"}],
                      attribution="RoseAnn Benson",
                      animation={"reveal_at": "threw Thomas Paine’s", "emphasis_at": "to read it",
                                 "emphasis": "The Age of Reason"})
        base = Image.open(io.BytesIO(compose(art, FONT))).convert("RGB")
        before = render.documentary_frame(base, 1, 2, 4)
        during = render.documentary_frame(base, 2.25, 2, 4)
        after = render.documentary_frame(base, 4.5, 2, 4)
        self.assertEqual(before.getpixel((650, 450)), BG)
        self.assertNotEqual(during.getpixel((650, 450)), BG)
        self.assertEqual(during.getpixel((950, 450)), BG)
        self.assertEqual(before.getpixel((200, 1060)), render.DOC_PANEL)
        self.assertEqual(after.getpixel((200, 1060)), render.DOC_GOLD)
        self.assertEqual(after.tobytes(), base.tobytes())
        self.assertEqual(base.getpixel((500, render.DOC_CAPTION_Y)), BG)
        self.assertEqual(before.crop((0, 1500, 1080, 1920)).tobytes(),
                         after.crop((0, 1500, 1080, 1920)).tobytes())

if __name__ == "__main__":
    unittest.main()
