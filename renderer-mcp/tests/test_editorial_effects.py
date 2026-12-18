import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from app.config import Config
from app.documentary import Graphic, compose, BG
from app.effect_catalog import EditorialEffect, catalog
from app.package import Package, Jobs, PackageError, validate, build_project
from app.script import handout_markdown, image_sheet

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT/"renderer/fonts/Montserrat-VariableFont_wght.ttf"
spec = importlib.util.spec_from_file_location("editorial_motion_test", ROOT/"renderer/editorial_motion.py")
motion = importlib.util.module_from_spec(spec)
spec.loader.exec_module(motion)
spec2 = importlib.util.spec_from_file_location("integrated_effects", ROOT/"renderer/render.py")
renderer = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(renderer)


def picture():
    import base64
    im = Image.new("RGB", (650, 1160), "#999977")
    b = io.BytesIO()
    im.save(b, "PNG")
    return "data:image/png;base64,"+base64.b64encode(b.getvalue()).decode()


def graphic(name):
    if name in ("comparison_bridge", "perspective_shift"):
        return dict(kind="comparison",heading="Two arguments", attribution="Example source",items=[
            dict(label="First",detail="Establish the question"),dict(label="Second",detail="Answer the question")])
    if name == "timeline_steps":
        return dict(kind="timeline",heading="What happened next", attribution="Example source",items=[
            dict(label="First",detail="Open"),dict(label="Second",detail="Develop"),dict(label="Third",detail="Conclude")])
    return dict(kind="source_highlight",heading="Exact phrase",excerpt="One exact phrase in this source.",
                highlight="exact phrase",attribution="Example source")


class EditorialEffects(unittest.TestCase):
    def test_catalog_and_frame_behavior(self):
        self.assertEqual(len(catalog()["effects"]),8)
        self.assertEqual({e["name"] for e in catalog()["effects"]}, set(motion.DURATIONS)|{"comparison_reveal","custom_recipe"})
        for name in motion.DURATIONS:
            with self.subTest(name=name):
                if name=="archive_spotlight":
                    still=Image.new("RGB",(1080,1920),(200,180,150))
                    geo={"region":[.2,.1,.8,.3]}
                    times=[2.]
                else:
                    times=[2.,4.] if name=="timeline_steps" else [2.]
                    cues=["first","second"] if len(times)==2 else ["first"]
                    g=Graphic.model_validate(dict(graphic(name),effect={"name":name,"cues":cues}))
                    geo={}
                    still=Image.open(io.BytesIO(compose(g,FONT,geo))).convert("RGB")
                before=motion.paint(still,name,1.,times,geo)
                during=motion.paint(still,name,2.25,times,geo)
                after=motion.paint(still,name,5.,times,geo)
                self.assertNotEqual(before.tobytes(),during.tobytes())
                self.assertNotEqual(before.tobytes(),after.tobytes())
                if name=="archive_spotlight":
                    self.assertEqual(still.getpixel((500,300)),after.getpixel((500,300)))
                    self.assertLess(after.getpixel((80,80))[0],still.getpixel((80,80))[0])
                if name=="timeline_steps":
                    box=geo["milestones"][-1]
                    self.assertEqual(before.getpixel((box[0]+50,box[1]+20)),BG)
                    self.assertEqual(after.tobytes(),still.tobytes())

    def test_staging_and_timeline_for_every_new_effect(self):
        for name in motion.DURATIONS:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                cfg=Config(jobs_dir=Path(tmp),gcs_bucket="")
                row=dict(narration="An opening phrase then a landmark event and finally a conclusion.")
                eff=dict(name=name,cues=["landmark event","finally"] if name=="timeline_steps" else ["landmark event"])
                if name=="archive_spotlight":
                    row.update(image=picture(),effect=dict(eff,region=[.2,.1,.8,.3]))
                else:
                    row["graphic"]=dict(graphic(name),effect=eff)
                pkg=Package.model_validate(dict(style="documentary",title="Test effect",rows=[row]))
                job=validate(cfg, Jobs(cfg), pkg, [])
                self.assertIn(name,handout_markdown(job["meta"],job["rows"],job["refs"]))
                self.assertTrue(image_sheet(job["job"],job["rows"],job["refs"]).startswith(b"\xff\xd8"))
                path=build_project(cfg,job,set())
                times=[]; letters=[]
                for i, w in enumerate(row['narration'].split()):
                    letters.extend(w+" ");times.extend([(i*.52,i*.52+.25)]*(len(w)+1))
                import json
                (path.parent/"tts/r01.json").write_text(json.dumps({"text":row["narration"],"ts":{"graph_chars":letters,"graph_times":times}}))
                with patch.object(renderer,"ffprobe_dur",return_value=7):
                    project=renderer.Project(path)
                self.assertEqual(project.timeline()["scenes"][0]["editorial_effect"],name)
                self.assertNotEqual(project.compose(1.,{}).tobytes(),project.compose(5.25,{}).tobytes())

    def test_validation(self):
        with self.assertRaises(ValueError):
            EditorialEffect(name="archive_spotlight",cues=["focus here"],region=[0,0,1,1])
        with self.assertRaises(ValueError):
            Graphic.model_validate(dict(graphic("timeline_steps"),effect={"name":"timeline_steps","cues":["just one"]}))
        with self.assertRaises(ValueError):
            Graphic.model_validate(dict(graphic("quote_underline"),effect={"name":"comparison_bridge","cues":["source"]}))
        row={"narration":"An opening with a cue and another cue.","image":picture(),
             "effect":{"name":"archive_spotlight","cues":["cue"],"region":[.2,.1,.8,.3]}}
        with tempfile.TemporaryDirectory() as tmp:
            cfg=Config(jobs_dir=Path(tmp),gcs_bucket="")
            for style,count,message in (("classic",1,"documentary"),("documentary",1,"unique"),("documentary",3,"at most two")):
                p=Package.model_validate(dict(style=style,title="Negative",rows=[row]*count))
                with self.assertRaisesRegex(PackageError,message):validate(cfg,Jobs(cfg),p,[])

if __name__ == "__main__":
    unittest.main()
