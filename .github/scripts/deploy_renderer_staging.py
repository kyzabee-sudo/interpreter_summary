"""Deploy a reviewed image and an allowlisted config to the existing staging service."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PROJECT = "interpreter-renderer-stg"
PROD_PROJECT = "boxwood-veld-512615-p5"
REGION = "us-central1"
SERVICE = "renderer-mcp-stage"
IMAGE_REPO = f"{REGION}-docker.pkg.dev/{PROJECT}/renderer-staging/renderer"
PUBLIC_BASE_URL = "https://renderer-mcp-stage-590702571129.us-central1.run.app"
FLAGS = {
    "VISUAL_REUSE_ENABLED": ("0", "1"),
    "SCRIPT_DRAFT_ENABLED": ("0", "1"),
    "SCRIPT_REASONING_EFFORT": ("low", "medium", "high", "xhigh"),
    "SCRIPT_USE_PROVIDER_OUTPUT_LIMIT": ("0", "1"),
}


class Rejected(Exception):
    pass


def need(condition, message):
    if not condition:
        raise Rejected(message)


def requested(environ):
    entries = {"PUBLIC_BASE_URL": PUBLIC_BASE_URL}
    for key, allowed in FLAGS.items():
        raw = environ.get(key, "")
        if not raw:
            if key == "VISUAL_REUSE_ENABLED":
                entries[key] = "0"
            continue
        need(raw in allowed, f"Invalid {key}; expected {', '.join(allowed)}.")
        entries[key] = raw
    return entries


def validate(environ):
    need(
        (environ.get("PROJECT"), environ.get("PROD_PROJECT"), environ.get("REGION"),
         environ.get("SERVICE"), environ.get("REPOSITORY"), environ.get("GITHUB_REF"))
        == (PROJECT, PROD_PROJECT, REGION, SERVICE, "renderer-staging", "refs/heads/main"),
        "Refusing a target other than the approved staging workflow and service.",
    )
    run = environ.get("GITHUB_RUN_ID", "")
    attempt = environ.get("GITHUB_RUN_ATTEMPT", "")
    need(re.fullmatch(r"[0-9]{1,18}", run) and re.fullmatch(r"[0-9]{1,4}", attempt)
         and re.fullmatch(r"[0-9a-f]{40}", environ.get("TARGET_SHA", "")),
         "Missing or invalid run or reviewed image identifier.")
    return requested(environ), f"ci-{run}-{attempt}"


def cli(args, label, *, read=False):
    try:
        result = subprocess.run(
            ["gcloud", "run", *args, "--project", PROJECT, "--region", REGION],
            check=True, capture_output=True, text=True, timeout=330,
        )
        if read:
            return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        # Service and revision descriptions can include private environment fields.
        # Do not forward raw stdout, stderr, command arguments or configuration.
        raise Rejected(f"{label} failed. Inspect the staging Cloud Run operation.") from None


def ready_revision(doc):
    return doc.get("status", {}).get("latestReadyRevisionName")


def service():
    result = cli(["services", "describe", SERVICE, "--format=json"], "Read staging service", read=True)
    need(result.get("metadata", {}).get("name") == SERVICE, "Cloud Run returned the wrong service.")
    return result


def revision(name):
    need(re.fullmatch(r"renderer-mcp-stage-[a-z0-9-]+", name or ""), "Unexpected staging revision.")
    result = cli(["revisions", "describe", name, "--format=json"], "Read staging revision", read=True)
    need(result.get("metadata", {}).get("name") == name, "Cloud Run returned the wrong revision.")
    return result


def traffic_target(doc):
    traffic = doc.get("status", {}).get("traffic", [])
    rules = doc.get("spec", {}).get("traffic", [])
    positive = [r for r in traffic if r.get("percent", 0) > 0]
    need(len(positive) == 1 and positive[0].get("percent") == 100
         and not any(r.get("tag") for r in [*traffic, *rules]),
         "Staging has split or tagged traffic; review it rather than overriding it.")
    return positive[0].get("revisionName")


def runtime(spec, managed):
    containers = spec.get("containers", [])
    need(len(containers) == 1, "Expected exactly one staging renderer container.")
    env = containers[0].get("env", [])
    names = [entry["name"] for entry in env]
    need(len(set(names)) == len(names), "Duplicate staging environment names.")
    values = {entry["name"]: entry for entry in env}
    need(all("valueFrom" not in values.get(key, {}) and "valueSource" not in values.get(key, {})
             for key in managed), "A managed staging setting is a secret reference; refusing to overwrite it.")
    # Compare private binding descriptors only in-process; never print them.
    return containers[0], values, {
        "unmanaged_env": {key: entry for key, entry in values.items() if key not in managed},
        "mounts": containers[0].get("volumeMounts", []),
        "volumes": spec.get("volumes", []),
        "runtime": spec.get("serviceAccountName"),
    }


def verify_candidate(doc, name, image, entries, baseline):
    ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                for c in doc.get("status", {}).get("conditions", []))
    need(ready and doc.get("metadata", {}).get("name") == name, "Candidate is not Ready.")
    container, values, preserved = runtime(doc.get("spec", {}), entries)
    need(container.get("image") == image, "Candidate image is not the reviewed digest.")
    resolved = doc.get("status", {}).get("imageDigest")
    need(not resolved or resolved.endswith(image.split("@", 1)[1]), "Resolved digest does not match.")
    need(all(values.get(key, {}).get("value") == value for key, value in entries.items()),
         "Candidate did not apply the pinned staging URL and requested settings.")
    need(baseline == preserved, "Candidate changed settings or bindings outside the allowlist.")


def deploy(environ, image):
    entries, suffix = validate(environ)
    need(re.fullmatch(re.escape(IMAGE_REPO) + r"@sha256:[0-9a-f]{64}", image),
         "Refusing an unpinned or non-staging image.")
    candidate = f"{SERVICE}-{suffix}"
    before = service()
    previous = traffic_target(before)
    current = revision(previous)
    # Only permit a stale tagged template to differ in settings this run will
    # actually reset. Otherwise an image update could inherit missing bindings.
    _, _, baseline = runtime(current.get("spec", {}), entries)
    _, _, template = runtime(before.get("spec", {}).get("template", {}).get("spec", {}), entries)
    need(baseline == template,
         "Latest template and serving revision differ outside the allowlist; no changes made. "
         "Have a staging admin review and restore the known-good settings and bindings.")
    updates = ",".join(f"{key}={value}" for key, value in sorted(entries.items()))
    cli(["services", "update", SERVICE, "--image", image, "--revision-suffix", suffix,
         "--update-env-vars", updates, "--no-traffic", "--quiet"], "Create zero-traffic staging revision")
    verify_candidate(revision(candidate), candidate, image, entries, baseline)
    staged = service()
    need(ready_revision(staged) == candidate
         and staged.get("status", {}).get("latestCreatedRevisionName") == candidate
         and traffic_target(staged) == previous,
         "Staging changed while verifying the revision. Traffic was not promoted by this run.")
    cli(["services", "update-traffic", SERVICE, "--to-latest", "--quiet"], "Promote staging traffic to latest")
    after = service()
    need(ready_revision(after) == candidate and traffic_target(after) == candidate
         and any(r.get("latestRevision") and r.get("percent") == 100
                 for r in after.get("spec", {}).get("traffic", [])),
         "Could not verify 100% LATEST traffic on this candidate. Check staging immediately.")
    return candidate


def main(argv):
    try:
        if argv == ["--validate"]:
            validate(os.environ)
            print("Staging target and non-secret settings validated.")
            return 0
        need(len(argv) == 1, "Expected one staging image by digest.")
        name = deploy(os.environ, argv[0])
        message = f"Staging is serving 100% LATEST on verified revision {name}."
        print(message)
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as out:
            out.write(f"\n{message}\n")
        return 0
    except Rejected as error:
        print(error, file=sys.stderr)
        return 1
    except Exception:
        print("Unexpected staging state; stopped. No configuration contents were logged.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
