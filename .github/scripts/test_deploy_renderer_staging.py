"""Staging routing and configuration regression tests; no Cloud Run access."""
import copy
import unittest
from unittest.mock import patch

import deploy_renderer_staging as deploy

IMAGE = deploy.IMAGE_REPO + "@sha256:" + "0" * 64
RUN_ENV = dict(PROJECT=deploy.PROJECT, PROD_PROJECT=deploy.PROD_PROJECT, REGION=deploy.REGION,
               SERVICE=deploy.SERVICE, REPOSITORY="renderer-staging", GITHUB_REF="refs/heads/main",
               GITHUB_RUN_ID="559", GITHUB_RUN_ATTEMPT="2", TARGET_SHA="1" * 40)
OLD = "renderer-mcp-stage-00014-s27"
SMOKE = "renderer-mcp-stage-00016-qen"
NEW = "renderer-mcp-stage-ci-559-2"

ENV = [
    {"name": "SCRIPT_GEMINI_API_KEY", "valueFrom": {"secretKeyRef": {"name": "fixture-key", "key": "2"}}},
    {"name": "SCRIPT_DRAFT_ENABLED", "value": "1"},
    {"name": "PUBLIC_BASE_URL", "value": deploy.PUBLIC_BASE_URL},
    {"name": "VISUAL_REUSE_ENABLED", "value": "0"},
]


def spec(env, image=IMAGE):
    return {"serviceAccountName": "fixture@example.invalid", "containers": [{"image": image, "env": copy.deepcopy(env)}]}


def rev(name, env=ENV, image=IMAGE, ready=True):
    return {"metadata": {"name": name}, "spec": spec(env, image), "status": {
        "imageDigest": image, "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
    }}


def svc(latest, serving, *, follows=False, env=ENV):
    return {"metadata": {"name": deploy.SERVICE},
            "spec": {"template": {"spec": spec(env)}, "traffic": [
                {"percent": 100, "latestRevision": True} if follows else {"percent": 100, "revisionName": serving},
            ]}, "status": {"latestReadyRevisionName": latest, "latestCreatedRevisionName": latest,
                          "traffic": [{"percent": 100, "revisionName": serving}]}}


class Routing(unittest.TestCase):
    def simulate(self, *, before=None, candidate=None, staged=None, after=None, environ=None, image=IMAGE):
        docs = [before or svc(SMOKE, OLD), rev(OLD), None, candidate or rev(NEW),
                staged or svc(NEW, OLD), None, after or svc(NEW, NEW, follows=True)]
        fake = patch.object(deploy, "cli", side_effect=docs)
        with fake as cli:
            try:
                self.assertEqual(deploy.deploy(environ or RUN_ENV, image), NEW)
                error = ""
            except deploy.Rejected as exc:
                error = str(exc)
            return error, [call.args[0] for call in cli.call_args_list]

    def test_clean_replacement_of_tagged_base_and_flag_and_repin(self):
        template = copy.deepcopy(ENV)
        template[-1]["value"] = "1"
        template[-2]["value"] = "https://inactive---stage.invalid"
        error, commands = self.simulate(before=svc(SMOKE, OLD, env=template))
        self.assertEqual(error, "")
        self.assertEqual(commands[2],
                         ["services", "update", deploy.SERVICE, "--image", IMAGE,
                          "--revision-suffix", "ci-559-2", "--update-env-vars",
                          f"PUBLIC_BASE_URL={deploy.PUBLIC_BASE_URL},VISUAL_REUSE_ENABLED=0",
                          "--no-traffic", "--quiet"])
        self.assertEqual(commands[5], ["services", "update-traffic", deploy.SERVICE, "--to-latest", "--quiet"])
        self.assertNotIn("fixture-key", str(commands))

    def test_nonsecret_allowlist_and_defaults(self):
        env = dict(RUN_ENV, SCRIPT_DRAFT_ENABLED="1", SCRIPT_REASONING_EFFORT="high",
                   SCRIPT_USE_PROVIDER_OUTPUT_LIMIT="1", SCRIPT_GEMINI_API_KEY="not-a-workflow-setting")
        self.assertEqual(deploy.validate(env)[0], {
            "VISUAL_REUSE_ENABLED": "0", "SCRIPT_DRAFT_ENABLED": "1", "SCRIPT_REASONING_EFFORT": "high",
            "SCRIPT_USE_PROVIDER_OUTPUT_LIMIT": "1", "PUBLIC_BASE_URL": deploy.PUBLIC_BASE_URL,
        })
        for key, raw in [("SCRIPT_REASONING_EFFORT", "default"), ("VISUAL_REUSE_ENABLED", "1,OTHER=1"),
                         ("SCRIPT_DRAFT_ENABLED", "true"), ("SCRIPT_USE_PROVIDER_OUTPUT_LIMIT", "1\n")]:
            with self.subTest(key=key):
                error, calls = self.simulate(environ=dict(RUN_ENV, **{key: raw}))
                self.assertIn(key, error)
                self.assertEqual(calls, [])

    def test_wrong_target_or_image_never_reaches_cloud(self):
        for env, image in [(dict(RUN_ENV, PROJECT=deploy.PROD_PROJECT), IMAGE),
                           (dict(RUN_ENV, GITHUB_REF="refs/heads/topic"), IMAGE),
                           (RUN_ENV, IMAGE.split("@")[0] + ":latest")]:
            self.assertEqual(self.simulate(environ=env, image=image)[1], [])

    def test_lost_secret_binding_in_inactive_template_stops_before_update(self):
        error, calls = self.simulate(before=svc(SMOKE, OLD, env=ENV[1:]))
        self.assertIn("outside the allowlist", error)
        self.assertEqual(len(calls), 2)

    def test_secret_backed_managed_name_is_never_overwritten(self):
        env = copy.deepcopy(ENV)
        env[-1] = {"name": "VISUAL_REUSE_ENABLED", "valueFrom": {"secretKeyRef": {"name": "secret", "key": "1"}}}
        error, calls = self.simulate(before=svc(SMOKE, OLD, env=env))
        self.assertIn("secret reference", error)
        self.assertEqual(len(calls), 2)

    def test_unready_wrong_digest_and_latest_race_never_promote(self):
        newer = "renderer-mcp-stage-other-run"
        for options in [dict(candidate=rev(NEW, ready=False)), dict(candidate=rev(NEW, image=IMAGE[:-1]+"1")),
                        dict(staged=svc(newer, OLD))]:
            with self.subTest(options=options):
                error, calls = self.simulate(**options)
                self.assertTrue(error)
                self.assertFalse(any("update-traffic" in call for call in calls))

    def test_split_or_tagged_routes_are_not_overridden(self):
        for traffic in [[{"percent": 50, "revisionName": OLD}, {"percent": 50, "revisionName": SMOKE}],
                        [{"percent": 100, "revisionName": OLD}, {"tag": "smoke", "revisionName": SMOKE}]]:
            before = svc(SMOKE, OLD)
            before["status"]["traffic"] = traffic
            error, calls = self.simulate(before=before)
            self.assertIn("split or tagged", error)
            self.assertEqual(len(calls), 1)

    def test_preflight_refuses_runtime_drift_without_printing_values(self):
        fixtures = [
            ("run.googleapis.com/cpu-throttling", lambda d: d.update(metadata={
                "annotations": {"run.googleapis.com/cpu-throttling": "false"}})),
            ("memory", lambda d: d["spec"]["containers"][0].update(resources={"limits": {"memory": "1Gi"}})),
            ("container_command", lambda d: d["spec"]["containers"][0].update(command=["private-example"])),
            ("container_concurrency", lambda d: d["spec"].update(containerConcurrency=11)),
            ("timeout_seconds", lambda d: d["spec"].update(timeoutSeconds=12)),
        ]
        for field, change in fixtures:
            with self.subTest(field=field):
                doc = svc(SMOKE, OLD)
                change(doc["spec"]["template"])
                error, calls = self.simulate(before=doc)
                self.assertIn(field, error)
                self.assertNotIn("private-example", error)
                self.assertNotIn("1Gi", error)
                self.assertEqual(len(calls), 2)

    def test_candidate_runtime_drift_prevents_promotion(self):
        candidate = rev(NEW)
        candidate["metadata"]["annotations"] = {"autoscaling.knative.dev/maxScale": "99"}
        error, calls = self.simulate(candidate=candidate)
        self.assertIn("autoscaling.knative.dev/maxScale", error)
        self.assertNotIn("99", error)
        self.assertFalse(any("update-traffic" in call for call in calls))

    def test_generated_metadata_and_equivalent_cpu_memory_are_not_drift(self):
        homes = svc(SMOKE, OLD)
        template = homes["spec"]["template"]
        template["metadata"] = {"annotations": {"run.googleapis.com/operation-id": "one"}}
        template["spec"]["containers"][0]["resources"] = {"limits": {"cpu": "1", "memory": "1Gi"}}
        served = rev(OLD)
        served["metadata"]["annotations"] = {"run.googleapis.com/operation-id": "two",
                                             "run.googleapis.com/cpu-throttling": "true"}
        served["spec"]["containers"][0]["resources"] = {"limits": {"cpu": "1000m", "memory": "1024Mi"}}
        self.assertEqual(deploy.runtime(template, deploy.requested({}))[2],
                         deploy.runtime(served, deploy.requested({}))[2])

    def test_postcheck_requires_latest_traffic_policy(self):
        error, calls = self.simulate(after=svc(NEW, NEW))
        self.assertIn("100% LATEST", error)
        self.assertIn("--to-latest", calls[5])

    def test_cli_never_reports_raw_environment_or_run_response(self):
        from subprocess import CalledProcessError
        with patch.object(deploy.subprocess, "run", side_effect=CalledProcessError(1, "fake", stderr="PRIVATE")) as run:
            with self.assertRaises(deploy.Rejected) as exc:
                deploy.cli(["services", "describe", deploy.SERVICE], "Read stage", read=True)
        self.assertNotIn("PRIVATE", str(exc.exception))
        self.assertEqual(run.call_args.args[0][-4:], ["--project", deploy.PROJECT, "--region", deploy.REGION])


if __name__ == "__main__":
    unittest.main()
