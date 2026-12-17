import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from app.config import Config
from app.effect_catalog import EditorialEffect, RecipeStep, catalog
from app.package import Package, Jobs, PackageError, validate, build_project
from app.script import handout_markdown, image_sheet
from test_editorial_effects import motion, picture, renderer

A=[.16,.22,.46,.31]
B=[.53,.41,.85,.51]
ROW="First consider these words and then notice the echo across texts."
RECIPE={"name":"custom_recipe","purpose":"Show one verbal echo between two verified passages.",
        "cues":["these words","the echo"],
        "steps":[{"action":"underline","regions":[A,B],"duration":.4},
                 {"action":"connect","regions":[A,B],"duration":.5}]}


class CustomRecipe(unittest.TestCase):
    def test_painting_and_caps(self):
        base=Image.new("RGB",(1080,1920),"#506464")
        steps=EditorialEffect.model_validate(RECIPE).model_dump()["steps"]
        before=motion.custom_frame(base,0,[1,2],steps)
        first=motion.custom_frame(base,1.6,[1,2],steps)
        after=motion.custom_frame(base,3,[1,2],steps)
        self.assertEqual(base.tobytes(),before.tobytes())
        self.assertNotEqual(before.tobytes(),first.tobytes())
        self.assertNotEqual(first.tobytes(),after.tobytes())
        self.assertEqual(base.crop((0,1160,1080,1920)).tobytes(),after.crop((0,1160,1080,1920)).tobytes())

    def test_stage_handoff_for_still_and_graphic(self):
        for shape in ("image","graphic"):
            with self.subTest(shape=shape), tempfile.TemporaryDirectory() as tmp:
                cfg=Config(jobs_dir=Path(tmp),gcs_bucket="")
                row=dict(narration=ROW)
                if shape=="image":
                    row.update(image=picture(),effect=RECIPE)
                else:
                    row["graphic"]={"kind":"comparison","heading":"A textual echo","attribution":"Fixture only",
                                    "items":[{"label":"First","detail":"Text one"},{"label":"Second","detail":"Text two"}],"effect":RECIPE}
                pkg=Package.model_validate(dict(style="documentary",title="Recipe review",rows=[row]))
                v=validate(cfg,Jobs(cfg),pkg,[])
                approval=handout_markdown(v["meta"],v["rows"],v["refs"])
                self.assertIn(RECIPE["purpose"],approval)
                self.assertIn("2. connect on “the echo”",approval)
                self.assertTrue(image_sheet(v["job"],v["rows"],v["refs"]).startswith(b"\xff\xd8"))
                path=build_project(cfg,v,set())
                chars=[]; times=[]
                for i, word in enumerate(ROW.split()):
                    chars.extend(word+" ");times.extend([(i*.6,i*.6+.35)]*(len(word)+1))
                (path.parent/"tts/r01.json").write_text(json.dumps({"text":ROW,"ts":{"graph_chars":chars,"graph_times":times}}))
                with patch.object(renderer,"ffprobe_dur",return_value=8):
                    project=renderer.Project(path)
                self.assertEqual(project.timeline()["scenes"][0]["editorial_effect"],"custom_recipe")
                self.assertEqual(project.timeline()["scenes"][0]["effect_times"],[1.2,4.2])
                self.assertNotEqual(project.compose(1.5,{}).tobytes(),project.compose(5.,{}).tobytes())

    def test_reject_code_and_bad_recipes(self):
        c=catalog()
        self.assertIn("custom_recipe", {e["name"] for e in c["effects"]})
        for step in ({"action":"shell","regions":[A]}, {"action":"outline","regions":[[.2,.2,.7,.9]]},
                     {"action":"connect","regions":[A,A]}, {"action":"underline","regions":[A],"duration":10},
                     {"action":"reveal","regions":[A],"code":"untrusted"}):
            with self.assertRaises(ValueError):
                RecipeStep.model_validate(step)
        for override in ({"steps":RECIPE["steps"][:1]},{"purpose":" "},{"region":A}):
            with self.assertRaises(ValueError):
                EditorialEffect.model_validate(dict(RECIPE,**override))
        row={"narration":ROW,"image":picture(),"effect":RECIPE}
        with tempfile.TemporaryDirectory() as tmp:
            cfg=Config(jobs_dir=Path(tmp),gcs_bucket="")
            for style,rows,msg in (("classic",[row],"documentary"),("documentary",[row,row],"at most one")):
                with self.assertRaisesRegex(PackageError,msg):
                    validate(cfg,Jobs(cfg),Package(title="Negative",style=style,rows=rows),[])

if __name__ == "__main__":
    unittest.main()
