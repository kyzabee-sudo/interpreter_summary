"""Exercise guarded deploy and cleanup with fake Google Cloud and Docker commands."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SHA = "36304e0970c9a88dd9a233f11659e7eb05d0e2c4"
TAG = "visual-smoke-123-1"
BASE = "renderer-mcp-smoke-placeholder"
ORIGIN = "https://" + TAG + "---renderer-mcp-smoke-590702571129.us-central1.run.app"
MOCK = r'''
import json, os, pathlib, sys
args = sys.argv[1:]
folder = pathlib.Path(os.environ["RUNNER_TEMP"])
state = folder / "mock_state"
tag = "visual-smoke-123-1"
base = "renderer-mcp-smoke-placeholder"
with (folder / "operations").open("a") as f:
    f.write(pathlib.Path(sys.argv[0]).name + " " + " ".join(args[:4]) + "\n")
if pathlib.Path(sys.argv[0]).name == "docker":
    if args[:2] == ["image", "inspect"]:
        print(os.environ["TARGET_SHA"])
    sys.exit(0)
if args[:3] == ["run", "services", "describe"]:
    assert args[3] == "renderer-mcp-smoke"
    tagged = state.exists()
    cfg = {"metadata":{"name":"renderer-mcp-smoke"},"spec":{"traffic":[
      {"revisionName":base,"percent":100}],"template":{"spec":{
      "serviceAccountName":"renderer-smoke-runtime@interpreter-renderer-stg.iam.gserviceaccount.com",
      "containers":[{}]}}},
      "status":{"url":"https://renderer-mcp-smoke-590702571129.us-central1.run.app",
      "latestReadyRevisionName":"renderer-mcp-smoke-test" if tagged else base,
      "traffic":[{"revisionName":base,"percent":100}]}}
    if tagged:
        cfg["status"]["traffic"].append({"tag":tag,"revisionName":"renderer-mcp-smoke-test",
          "url":"https://" + tag + "---renderer-mcp-smoke-590702571129.us-central1.run.app"})
    if os.getenv("UNSAFE"):
        cfg["spec"]["template"]["spec"]["containers"][0]["env"] = [
          {"name":"GCS_BUCKET","value":"unrelated"}]
    print(json.dumps(cfg))
elif args[:3] == ["run", "services", "update"]:
    assert args[3] == "renderer-mcp-smoke" and "--no-traffic" in args
    assert args[args.index("--tag") + 1] == tag
    cfg = pathlib.Path(args[args.index("--env-vars-file") + 1]).read_text()
    assert 'VISUAL_REUSE_ENABLED: "1"' in cfg and 'SCRIPT_DRAFT_ENABLED: "0"' in cfg
    assert "GCS_BUCKET" not in cfg and "ELEVENLABS" not in cfg
    state.touch()
elif args[:3] == ["run", "services", "update-traffic"]:
    assert args[3] == "renderer-mcp-smoke" and args[args.index("--remove-tags") + 1] == tag
    state.unlink()
elif args[:4] == ["artifacts", "docker", "images", "describe"]:
    print("sha256:" + "d" * 64)
elif args[:2] != ["auth", "configure-docker"]:
    sys.exit(1)
'''

class Orchestration(unittest.TestCase):
    def model(self, *, failed=False, unsafe=False, wrong_project=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "renderer_visual_smoke_run.sh"
            shutil.copy2(Path(__file__).with_name(script.name), script)
            for name in ["gcloud", "docker"]:
                exe = root / name
                exe.write_text("#!" + sys.executable + "\n" + MOCK)
                exe.chmod(0o755)
            (root / "renderer_visual_smoke.py").write_text(
                "import os\n"
                f"assert os.environ['RENDERER_SMOKE_URL'] == {ORIGIN!r}\n"
                "assert len(os.environ['RENDERER_SMOKE_TOKEN']) == 64\n"
                "raise SystemExit(int(os.getenv('FAIL_SMOKE', '0')))\n"
            )
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", RUNNER_TEMP=str(root),
                       PROJECT="wrong-project" if wrong_project else "interpreter-renderer-stg",
                       PROD_PROJECT="boxwood-veld-512615-p5", REGION="us-central1",
                       SMOKE_PROJECT_NUMBER="590702571129", GITHUB_REF="refs/heads/main",
                       GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="1", TARGET_SHA=SHA,
                       GITHUB_STEP_SUMMARY=str(root / "summary"))
            if unsafe:
                env["UNSAFE"] = "1"
            if failed:
                env["FAIL_SMOKE"] = "1"
            proc = subprocess.run(["bash", str(script), "run"], env=env, capture_output=True, text=True, timeout=15)
            log = (root / "operations").read_text() if (root / "operations").exists() else ""
            self.assertFalse((root / "mock_state").exists(), proc.stderr)
            self.assertFalse((root / TAG / "runtime.env.yaml").exists(), proc.stderr)
            self.assertEqual(proc.returncode == 0, not (failed or unsafe or wrong_project), proc.stderr)
            if unsafe or wrong_project:
                self.assertNotIn("services update", log)
                self.assertNotIn("docker push", log)
            else:
                self.assertIn("gcloud run services update renderer-mcp-smoke", log)
                self.assertIn("gcloud run services update-traffic renderer-mcp-smoke", log)
            self.assertNotIn("renderer-mcp-stage", log)

    def test_pass_keeps_regular_traffic_and_removes_tag(self):
        self.model()

    def test_failed_smoke_still_removes_tag(self):
        self.model(failed=True)

    def test_rejects_risky_runtime_before_mutation(self):
        self.model(unsafe=True)

    def test_rejects_wrong_project_before_any_cloud_call(self):
        self.model(wrong_project=True)

if __name__ == "__main__":
    unittest.main()
