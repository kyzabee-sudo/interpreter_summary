#!/usr/bin/env bash
# This script never selects a service from workflow inputs.
set -Eeuo pipefail
umask 077
SERVICE=renderer-mcp-smoke
REPOSITORY=renderer-staging

validate() {
  [[ "${PROJECT:-}" == interpreter-renderer-stg &&
     "${PROD_PROJECT:-}" == boxwood-veld-512615-p5 &&
     "${PROJECT}" != "${PROD_PROJECT}" &&
     "${REGION:-}" == us-central1 &&
     "${SMOKE_PROJECT_NUMBER:-}" == 590702571129 &&
     "${GITHUB_REF:-}" == refs/heads/main &&
     "${GITHUB_RUN_ID:-}" =~ ^[0-9]{1,18}$ &&
     "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]{1,4}$ &&
     "${TARGET_SHA:-}" =~ ^[0-9a-f]{40}$ &&
     -d "${RUNNER_TEMP:-}" ]] || { echo 'Invalid staging smoke target.' >&2; return 1; }
  TAG="visual-smoke-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
  STATE="${RUNNER_TEMP}/${TAG}"
  # 63-character Cloud Run tag+service hostname label limit.
  (( ${#TAG} + 3 + ${#SERVICE} <= 63 ))
}

describe() {
  gcloud run services describe "$SERVICE" --project "$PROJECT" --region "$REGION" --format=json > "$1"
}

inspect() {
  python3 - "$@" <<'PY'
import json, re, sys
mode, filename, tag, *extra = sys.argv[1:]
with open(filename, encoding="utf-8") as f:
    doc = json.load(f)

def require(condition, message):
    if not condition:
        raise SystemExit(message)

require(doc.get("metadata", {}).get("name") == "renderer-mcp-smoke",
        "Not the dedicated smoke service.")
status = doc.get("status", {})
traffic = status.get("traffic", [])
tagged = [t for t in traffic if t.get("tag")]
regular = sorted((t["revisionName"], t["percent"]) for t in traffic if t.get("percent", 0) > 0)
require(sum(p for _, p in regular) == 100 and
        all(r.startswith("renderer-mcp-smoke-") for r, _ in regular),
        "Smoke service has an unexpected regular traffic baseline.")

if mode == "before":
    require(not tagged, "Unexpected existing test tag; have a maintainer inspect it first.")
    spec = doc.get("spec", {})
    require(all(not t.get("latestRevision") for t in spec.get("traffic", []) if t.get("percent", 0)),
            "Pin the placeholder to its exact revision before running this workflow.")
    template = spec.get("template", {}).get("spec", {})
    require(template.get("serviceAccountName") ==
            "renderer-smoke-runtime@interpreter-renderer-stg.iam.gserviceaccount.com",
            "Test service must use its dedicated no-permissions runtime account.")
    require(not template.get("volumes") and len(template.get("containers", [])) == 1,
            "Unexpected volumes, secrets or additional containers on test service.")
    container = template["containers"][0]
    allowed = {"MCP_AUTH_TOKEN", "PUBLIC_BASE_URL", "VISUAL_REUSE_ENABLED", "SCRIPT_DRAFT_ENABLED",
               "DOWNLOAD_TTL_SECONDS", "JOB_RETENTION_SECONDS"}
    require(not container.get("volumeMounts") and all(
        v.get("name") in allowed and "valueFrom" not in v and "valueSource" not in v
        for v in container.get("env", [])), "Unexpected test service environment or secret binding.")
    require(not container.get("command") and not container.get("args"), "Unexpected command override.")
    base = status.get("url", "").removeprefix("https://")
    require(re.fullmatch(r"renderer-mcp-smoke-(?:590702571129\.us-central1\.run\.app|[a-z0-9]+-uc\.a\.run\.app)", base),
            "Unexpected staging smoke host.")
    print(f"https://{tag}---{base}")
    from pathlib import Path
    Path(extra[0]).write_text(json.dumps(regular))
elif mode == "after":
    baseline, endpoint = extra
    require(json.loads(baseline) == [list(x) for x in regular], "Regular traffic changed unexpectedly.")
    require(len(tagged) == 1 and tagged[0].get("tag") == tag
            and not tagged[0].get("percent", 0) and tagged[0].get("url") == endpoint
            and tagged[0].get("revisionName") == status.get("latestReadyRevisionName"),
            "Tag was not verified at zero percent on the new revision.")
elif mode == "has-tag":
    sys.exit(0 if any(t.get("tag") == tag for t in tagged) else 3)
PY
}

cleanup() {
  # Only an invocation that passed preflight is permitted to mutate the test service.
  [[ -f "$STATE/armed" ]] || return 0
  describe "$STATE/cleanup.json" || return 1
  local status=0
  inspect has-tag "$STATE/cleanup.json" "$TAG" || status=$?
  if [[ "$status" == 3 ]]; then rm -f "$STATE/armed"; return 0; fi
  [[ "$status" == 0 ]] || return "$status"
  gcloud run services update-traffic "$SERVICE" --project "$PROJECT" --region "$REGION" \
    --remove-tags "$TAG" --quiet >/dev/null || return 1
  describe "$STATE/cleanup.json" || return 1
  inspect has-tag "$STATE/cleanup.json" "$TAG" || status=$?
  [[ "$status" == 3 ]] || { echo 'This smoke tag is still reachable; inspect cleanup.' >&2; return 1; }
  rm -f "$STATE/armed"
}

run() {
  mkdir -p "$STATE"
  describe "$STATE/before.json"
  local endpoint host token registry image image_tag digest
  endpoint="$(inspect before "$STATE/before.json" "$TAG" "$STATE/regular.json")"
  registry="$REGION-docker.pkg.dev"
  image="$registry/$PROJECT/$REPOSITORY/renderer"
  image_tag="$image:smoke-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
  docker load --input "$RUNNER_TEMP/renderer-image/renderer-image.tar.gz"
  [[ "$(docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' interpreter-renderer-build:ci)" == "$TARGET_SHA" ]]
  gcloud auth configure-docker "$registry" --quiet
  docker tag interpreter-renderer-build:ci "$image_tag"
  docker push "$image_tag"
  digest="$(gcloud artifacts docker images describe "$image_tag" --project "$PROJECT" --format='value(image_summary.digest)')"
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
  token="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  printf '::add-mask::%s\n' "$token"
  touch "$STATE/armed"
  trap 'rc=$?; cleanup || rc=1; exit "$rc"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  # Do not pass a credential in cloud CLI arguments or log output.
  cat > "$STATE/runtime.env.yaml" <<CONFIG
MCP_AUTH_TOKEN: "$token"
PUBLIC_BASE_URL: "$endpoint"
VISUAL_REUSE_ENABLED: "1"
SCRIPT_DRAFT_ENABLED: "0"
DOWNLOAD_TTL_SECONDS: "300"
JOB_RETENTION_SECONDS: "600"
CONFIG
  if ! gcloud run services update "$SERVICE" --project "$PROJECT" --region "$REGION" \
      --image "$image@$digest" --env-vars-file "$STATE/runtime.env.yaml" \
      --no-traffic --tag "$TAG" --max-instances=1 --no-cpu-throttling --quiet >/dev/null 2>&1; then
    rm -f "$STATE/runtime.env.yaml"
    echo 'Cloud Run did not create the isolated smoke revision. Inspect the staging operation without printing its environment.' >&2
    return 1
  fi
  rm -f "$STATE/runtime.env.yaml"
  describe "$STATE/after.json"
  inspect after "$STATE/after.json" "$TAG" "$(cat "$STATE/regular.json")" "$endpoint"
  printf '### Visual smoke test\n\nCommit: `%s`\n\nImage: `%s`\n\n' "$TARGET_SHA" "$digest" >> "$GITHUB_STEP_SUMMARY"
  RENDERER_SMOKE_TOKEN="$token" RENDERER_SMOKE_URL="$endpoint" RENDERER_SMOKE_TAG="$TAG" \
    python3 "$(dirname "$0")/renderer_visual_smoke.py"
  printf 'Passed the synthetic visual revision test.\n' >> "$GITHUB_STEP_SUMMARY"
}

validate
case "${1:-}" in
  validate) ;;
  run) run ;;
  cleanup) cleanup ;;
  *) exit 2 ;;
esac
