# Deploying the shared staging renderer

This change affects only the existing manually dispatched **Deploy isolated
renderer staging** workflow on protected `main`. It keeps the existing
staging Google identity, GitHub environment, exact reviewed SHA check and
staging-only Artifact Registry. It neither configures Secret Manager nor
accesses production. An administrator continues to manage secret bindings in
Google Cloud, outside the workflow.

In GitHub, go to Settings → Environments → **renderer-staging** → Environment
variables. These are the only configurable renderer keys that the workflow
passes to Cloud Run:

| Name | Accepted values | If unset |
| --- | --- | --- |
| `VISUAL_REUSE_ENABLED` | `0`, `1` | Explicitly set `0` |
| `SCRIPT_DRAFT_ENABLED` | `0`, `1` | Keep the current value |
| `SCRIPT_REASONING_EFFORT` | `low`, `medium`, `high`, `xhigh` | Keep the current value |
| `SCRIPT_USE_PROVIDER_OUTPUT_LIMIT` | `0`, `1` | Keep the current value |

Prefer staging environment variables, not repository-level fallback variables.
Keep visual reuse off on shared staging unless capture and retention for
normal staging jobs have been approved; setting it to `1` archives exact
audio and timing for every eligible completed render on that revision. It is
not needed to retain the earlier isolated smoke test result. Do not paste
secrets into any of these settings. The workflow always sets
`PUBLIC_BASE_URL=https://renderer-mcp-stage-590702571129.us-central1.run.app`,
not the temporary smoke-test hostname.

## Rollout and failure handling

The workflow accepts a pinned or LATEST 100% staging assignment with no tags.
It refuses split traffic, experimental tags, or a latest template that differs
from the serving revision in unmanaged env entries, secret bindings, volumes,
mounts, runtime identity, CPU/memory, entry point, request limits, or
behavior-affecting revision annotations such as CPU allocation or scaling.
It reports differing field names, never values. If one of the unset optional fields differs, set
the intended allowlisted value explicitly before retrying. An existing
unmanaged drift needs one-time staging admin review; the workflow never
copies or overwrites those bindings to get a deploy through. Use the existing
Google Cloud admin process for changes to secrets.

The new image is deployed by digest at zero traffic. After push, the workflow
pins the unique `linux/amd64` image digest, including when the registry tag
resolves to an OCI index with a build attestation. Cloud Run records that
runnable digest on the revision. Only after the workflow checks the exact
ready revision, image, URL, settings and unchanged bindings does it direct
100% of traffic to that verified candidate by revision name. It does not
use LATEST: after a zero-traffic deploy, `latestCreatedRevisionName` can
name the new candidate while `latestReadyRevisionName` stays on an older
revision, so following LATEST could send traffic to the wrong revision.
The workflow then checks that 100% of traffic is serving on the candidate
with no tags or split traffic. After an approved rollout, an
operator can use read-only `renderer_status` to check Neon/High and a null
maximum output token limit (Google’s default), without making a Gemini call. Do not make concurrent manual
Cloud Run changes during this workflow: its GitHub concurrency group
serializes workflow runs, not console/API actions. A failed pre-promotion
check leaves the prior revision serving; a no-traffic deploy can pin it.
Do not choose LATEST manually unless you have verified the latest template
is safe. If post-promotion verification fails or a rollout is unhealthy,
inspect staging immediately and pin the known-good prior revision through
the existing Cloud Run admin process; never change production.
