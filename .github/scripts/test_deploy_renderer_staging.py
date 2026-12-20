"""Staging routing and configuration regression tests; no Cloud Run access."""
import copy
import hashlib
import json
import unittest
from unittest.mock import patch

import deploy_renderer_staging as deploy

IMAGE = deploy.IMAGE_REPO + "@sha256:" + "0" * 64
AMD64_DIGEST = "sha256:" + "a" * 64
ATTEST_DIGEST = "sha256:" + "b" * 64
OTHER_DIGEST = "sha256:" + "c" * 64
AMD64_IMAGE = deploy.IMAGE_REPO + "@" + AMD64_DIGEST
RUN_ENV = dict(PROJECT=deploy.PROJECT, PROD_PROJECT=deploy.PROD_PROJECT, REGION=deploy.REGION,
               SERVICE=deploy.SERVICE, REPOSITORY="renderer-staging", GITHUB_REF="refs/heads/main",
               GITHUB_RUN_ID="559", GITHUB_RUN_ATTEMPT="2", TARGET_SHA="1" * 40)
OLD = "renderer-mcp-stage-00014-s27"
SMOKE = "renderer-mcp-stage-00016-qen"
PREV_CI = "renderer-mcp-stage-ci-100-1"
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


def svc(latest, serving, *, follows=False, env=ENV, created=None):
    created = latest if created is None else created
    return {"metadata": {"name": deploy.SERVICE},
            "spec": {"template": {"spec": spec(env)}, "traffic": [
                {"percent": 100, "latestRevision": True} if follows else {"percent": 100, "revisionName": serving},
            ]}, "status": {"latestReadyRevisionName": latest, "latestCreatedRevisionName": created,
                          "traffic": [{"percent": 100, "revisionName": serving}]}}


def encoded(doc):
    return json.dumps(doc, separators=(",", ":"), sort_keys=True).encode()


def digest_of(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def image_doc():
    return {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                   "digest": "sha256:" + "d" * 64, "size": 1},
        "layers": [],
    }


def index_doc(amd64_digest, *, extra=None, attest=True):
    manifests = [{
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "digest": amd64_digest,
        "size": 1,
        "platform": {"architecture": "amd64", "os": "linux"},
    }]
    if attest:
        manifests.append({
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "digest": ATTEST_DIGEST,
            "size": 1,
            "platform": {"architecture": "unknown", "os": "unknown"},
            "annotations": {"vnd.docker.reference.type": "attestation-manifest",
                            "vnd.docker.reference.digest": amd64_digest},
        })
    if extra:
        manifests.extend(extra)
    return {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": manifests}


def passthrough_pin(image):
    return deploy.pinned_image(image)


class Routing(unittest.TestCase):
    def simulate(self, *, before=None, previous=OLD, candidate=None, staged=None, after=None,
                 environ=None, image=IMAGE):
        # Model live Cloud Run: a zero-traffic candidate becomes latestCreated
        # while latestReady can remain on an older revision.
        docs = [before or svc(SMOKE, previous), rev(previous), None, candidate or rev(NEW),
                staged or svc(SMOKE, previous, created=NEW), None, after or svc(SMOKE, NEW)]
        fake = patch.object(deploy, "cli", side_effect=docs)
        pin = patch.object(deploy, "pin_runnable_image", side_effect=passthrough_pin)
        with fake as cli, pin:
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
        self.assertEqual(commands[5],
                         ["services", "update-traffic", deploy.SERVICE, "--to-revisions", f"{NEW}=100", "--quiet"])
        self.assertNotIn("--to-latest", commands[5])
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

    def test_stale_latest_ready_promotes_verified_candidate_by_name(self):
        # First deploy: traffic pinned to 00014-s27, latestReady stuck on 00016-qen.
        error, commands = self.simulate(
            before=svc(SMOKE, OLD),
            staged=svc(SMOKE, OLD, created=NEW),
            after=svc(SMOKE, NEW),
        )
        self.assertEqual(error, "")
        self.assertEqual(commands[5],
                         ["services", "update-traffic", deploy.SERVICE, "--to-revisions", f"{NEW}=100", "--quiet"])
        self.assertNotIn("--to-latest", str(commands))

    def test_subsequent_deploy_promotes_new_ci_revision_by_name(self):
        error, commands = self.simulate(
            previous=PREV_CI,
            before=svc(SMOKE, PREV_CI),
            staged=svc(SMOKE, PREV_CI, created=NEW),
            after=svc(SMOKE, NEW),
        )
        self.assertEqual(error, "")
        self.assertEqual(commands[1], ["revisions", "describe", PREV_CI, "--format=json"])
        self.assertEqual(commands[5],
                         ["services", "update-traffic", deploy.SERVICE, "--to-revisions", f"{NEW}=100", "--quiet"])
        self.assertNotIn("--to-latest", str(commands))

    def test_created_revision_race_or_moved_traffic_never_promotes(self):
        newer = "renderer-mcp-stage-other-run"
        for staged in [svc(NEW, OLD, created=newer), svc(SMOKE, SMOKE, created=NEW)]:
            with self.subTest(staged=staged):
                error, calls = self.simulate(staged=staged)
                self.assertIn("Staging changed while verifying", error)
                self.assertFalse(any("update-traffic" in call for call in calls))

    def test_postcheck_requires_full_traffic_on_candidate(self):
        error, calls = self.simulate(after=svc(SMOKE, OLD))
        self.assertIn("100% traffic", error)
        self.assertEqual(calls[5],
                         ["services", "update-traffic", deploy.SERVICE, "--to-revisions", f"{NEW}=100", "--quiet"])
        split = svc(SMOKE, NEW)
        split["status"]["traffic"] = [
            {"percent": 50, "revisionName": NEW},
            {"percent": 50, "revisionName": OLD},
        ]
        error, calls = self.simulate(after=split)
        self.assertIn("split or tagged", error)
        tagged = svc(SMOKE, NEW)
        tagged["spec"]["traffic"] = [
            {"percent": 100, "revisionName": NEW},
            {"tag": "smoke", "revisionName": SMOKE},
        ]
        error, calls = self.simulate(after=tagged)
        self.assertIn("split or tagged", error)

    def test_cli_never_reports_raw_environment_or_run_response(self):
        from subprocess import CalledProcessError
        with patch.object(deploy.subprocess, "run", side_effect=CalledProcessError(1, "fake", stderr="PRIVATE")) as run:
            with self.assertRaises(deploy.Rejected) as exc:
                deploy.cli(["services", "describe", deploy.SERVICE], "Read stage", read=True)
        self.assertNotIn("PRIVATE", str(exc.exception))
        self.assertEqual(run.call_args.args[0][-4:], ["--project", deploy.PROJECT, "--region", deploy.REGION])


class DigestPinning(unittest.TestCase):
    def store_for(self, mapping):
        def fetch(image):
            deploy.pinned_image(image)
            return mapping[image]
        return fetch

    def test_single_manifest_digest_is_kept(self):
        raw = encoded(image_doc())
        image = deploy.IMAGE_REPO + "@" + digest_of(raw)
        self.assertEqual(deploy.pin_runnable_image(image, fetch=self.store_for({image: raw})), image)

    def test_single_manifest_deploy_requires_the_same_digest(self):
        raw = encoded(image_doc())
        image = deploy.IMAGE_REPO + "@" + digest_of(raw)
        docs = [svc(SMOKE, OLD), rev(OLD), None, rev(NEW, image=image),
                svc(SMOKE, OLD, created=NEW), None, svc(SMOKE, NEW)]
        with patch.object(deploy, "raw_manifest", side_effect=self.store_for({image: raw})), \
             patch.object(deploy, "cli", side_effect=docs) as cli:
            self.assertEqual(deploy.deploy(RUN_ENV, image), NEW)
        self.assertEqual(cli.call_args_list[2].args[0][4], image)
        mismatched = [svc(SMOKE, OLD), rev(OLD), None, rev(NEW, image=IMAGE),
                      svc(SMOKE, OLD, created=NEW), None, svc(SMOKE, NEW)]
        with patch.object(deploy, "raw_manifest", side_effect=self.store_for({image: raw})), \
             patch.object(deploy, "cli", side_effect=mismatched) as cli:
            with self.assertRaises(deploy.Rejected) as exc:
                deploy.deploy(RUN_ENV, image)
        self.assertIn("reviewed digest", str(exc.exception))
        self.assertFalse(any("update-traffic" in call.args[0] for call in cli.call_args_list))

    def test_index_resolves_to_unique_linux_amd64_digest(self):
        child = encoded(image_doc())
        amd64 = digest_of(child)
        index = encoded(index_doc(amd64))
        reviewed = deploy.IMAGE_REPO + "@" + digest_of(index)
        pinned = deploy.IMAGE_REPO + "@" + amd64
        store = {reviewed: index, pinned: child}
        self.assertEqual(deploy.pin_runnable_image(reviewed, fetch=self.store_for(store)), pinned)

    def test_index_deploy_accepts_cloud_run_resolved_amd64_digest(self):
        child = encoded(image_doc())
        amd64_image = deploy.IMAGE_REPO + "@" + digest_of(child)
        index = encoded(index_doc(digest_of(child)))
        reviewed = deploy.IMAGE_REPO + "@" + digest_of(index)
        store = {reviewed: index, amd64_image: child}
        docs = [svc(SMOKE, OLD), rev(OLD), None, rev(NEW, image=amd64_image),
                svc(SMOKE, OLD, created=NEW), None, svc(SMOKE, NEW)]
        with patch.object(deploy, "raw_manifest", side_effect=self.store_for(store)), \
             patch.object(deploy, "cli", side_effect=docs) as cli:
            self.assertEqual(deploy.deploy(RUN_ENV, reviewed), NEW)
        self.assertEqual(cli.call_args_list[2].args[0][4], amd64_image)
        self.assertEqual(cli.call_args_list[5].args[0],
                         ["services", "update-traffic", deploy.SERVICE, "--to-revisions", f"{NEW}=100", "--quiet"])
        self.assertNotIn("--to-latest", cli.call_args_list[5].args[0])

    def test_resolved_or_mismatched_candidate_digest_never_promotes(self):
        child = encoded(image_doc())
        amd64_image = deploy.IMAGE_REPO + "@" + digest_of(child)
        index = encoded(index_doc(digest_of(child)))
        reviewed = deploy.IMAGE_REPO + "@" + digest_of(index)
        store = {reviewed: index, amd64_image: child}
        for candidate_image in (reviewed, deploy.IMAGE_REPO + "@" + OTHER_DIGEST, IMAGE):
            with self.subTest(candidate_image=candidate_image):
                docs = [svc(SMOKE, OLD), rev(OLD), None, rev(NEW, image=candidate_image),
                        svc(SMOKE, OLD, created=NEW), None, svc(SMOKE, NEW)]
                with patch.object(deploy, "raw_manifest", side_effect=self.store_for(store)), \
                     patch.object(deploy, "cli", side_effect=docs) as cli:
                    with self.assertRaises(deploy.Rejected) as exc:
                        deploy.deploy(RUN_ENV, reviewed)
                self.assertIn("reviewed digest", str(exc.exception))
                self.assertFalse(any("update-traffic" in call.args[0] for call in cli.call_args_list))

    def test_index_without_unique_amd64_or_with_tampered_bytes_is_rejected(self):
        child = encoded(image_doc())
        amd64 = digest_of(child)
        missing = encoded({
            "schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [{
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": OTHER_DIGEST, "size": 1,
                "platform": {"architecture": "arm64", "os": "linux"},
            }],
        })
        duplicate = encoded(index_doc(amd64, extra=[{
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "digest": OTHER_DIGEST, "size": 1,
            "platform": {"architecture": "amd64", "os": "linux"},
        }]))
        valid_index = encoded(index_doc(amd64))
        cases = [
            (deploy.IMAGE_REPO + "@" + digest_of(missing), {deploy.IMAGE_REPO + "@" + digest_of(missing): missing}),
            (deploy.IMAGE_REPO + "@" + digest_of(duplicate),
             {deploy.IMAGE_REPO + "@" + digest_of(duplicate): duplicate,
              AMD64_IMAGE: child, deploy.IMAGE_REPO + "@" + OTHER_DIGEST: child}),
            (deploy.IMAGE_REPO + "@" + digest_of(valid_index),
             {deploy.IMAGE_REPO + "@" + digest_of(valid_index): valid_index + b" "}),
            (IMAGE.split("@")[0] + ":latest", {}),
        ]
        for image, store in cases:
            with self.subTest(image=image):
                with self.assertRaises(deploy.Rejected):
                    deploy.pin_runnable_image(image, fetch=self.store_for(store))

    def test_manifest_inspect_never_reports_raw_registry_output(self):
        from subprocess import CalledProcessError
        image = IMAGE
        with patch.object(deploy.subprocess, "run",
                          side_effect=CalledProcessError(1, "fake", stderr="PRIVATE")) as run:
            with self.assertRaises(deploy.Rejected) as exc:
                deploy.raw_manifest(image)
        self.assertNotIn("PRIVATE", str(exc.exception))
        self.assertEqual(run.call_args.args[0][:5],
                         ["docker", "buildx", "imagetools", "inspect", "--raw"])


if __name__ == "__main__":
    unittest.main()
