# Hardware-independent renderer smoke test

This is separate from ordinary staging deployment. The `visual-smoke` operation
builds the exact approved renderer commit on a GitHub-hosted runner and deploys
that image by digest to a **zero-traffic tagged revision of the dedicated
`renderer-mcp-smoke` service**. It never writes settings for
`renderer-mcp-stage` (the Foundation's shared staging app), production, IAM,
or Secret Manager. The ordinary `deploy` operation is unchanged.

## One-time Foundation admin bootstrap (not performed by this PR)

1. In `interpreter-renderer-stg` / `us-central1`, provision
   `renderer-smoke-runtime@interpreter-renderer-stg.iam.gserviceaccount.com`
   with **no project, Secret Manager, storage, or production roles**.
2. Create the dedicated `renderer-mcp-smoke` service with a trusted placeholder
   that serves no workspace functions. Pin 100% of its regular traffic to that
   exact placeholder revision (not “latest”), with no tags and no secrets,
   buckets, attached volumes, provider credentials, or ChatGPT app. Record CPU
   and memory limits from the working shared staging renderer as a reference,
   then explicitly choose bounded limits for the placeholder. The smoke revision
   inherits those limits; the workflow sets instance count and CPU allocation
   mode, not CPU count or RAM. FFmpeg intermediates, both MP4s, and the reuse
   archives use local filesystem space, which [counts against Cloud Run memory](https://docs.cloud.google.com/run/docs/container-contract#memory).
   Do not assume the 512 MiB service default is sufficient. If the first run
   restarts mid-render, check for memory-limit events before changing auth.

   Verify that the project permits an invocation path from the hosted runner
   to the tagged `run.app` URL. The harness expects a **renderer-generated 401**
   without its application bearer and a successful authenticated call. A Cloud
   Run IAM rejection is not that test. If the approved ingress/IAM policy does
   not allow this application-authenticated path, do not loosen it; adapt and
   test an approved infrastructure-authenticated invocation path first. The
   placeholder must expose nothing sensitive.
3. Give the **existing** staging deployer Cloud Run Developer on that
   **one new service** and Service Account User on the dedicated runtime
   account. Keep its already-scoped Artifact Registry Writer and existing
   restricted WIF identity. Do not add Google Cloud project-wide roles,
   permanent service account keys, secret readers, or production roles. Both
   workflow modes use the same deploy identity, which can update both staging
   services; the smoke target separation is enforced by the reviewed workflow,
   not by separate IAM principals.
4. Review and merge the workflow normally. Initially leave
   `RENDERER_VISUAL_SMOKE_ON_MAIN` unset. Run Actions →
   **Deploy isolated renderer staging** on `main` with operation
   `visual-smoke` and a full approved SHA that includes the feature. PR #18's
   existing approved SHA is `36304e0970c9a88dd9a233f11659e7eb05d0e2c4`.
   There is no need to unlock the branch again for that SHA.
5. After a successful manual run and when main contains PR #18's renderer
   feature, optionally set repository variable `RENDERER_VISUAL_SMOKE_ON_MAIN=true`.
   Then relevant reviewed merges to main trigger synthetic tests without a
   browser dispatch. Regular staging deploys still require action through
   the separate `deploy` mode. The main/environment/repo WIF restrictions
   and branch protections stay in place.
6. For handoff acceptance, have a second named Foundation maintainer run the
   approved test using their own account without Kyler or his PC. Confirm the
   test tag is gone and the exact placeholder still serves 100% of untagged
   traffic. This demonstrates operational handoff, not repository ownership transfer.

## What the run proves

The harness produces a tone and two images on the runner. It checks an
unauthenticated request is refused, performs the baseline and visual-only
rerender, checks source job lineage and no voice activity, verifies the
requested sideways pan and changed video, and compares encoded audio and
duration. The renderer refuses release unless the exact cue timing passes its
own comparison. Tone-based cues test preservation, not speech alignment.
The local-only cache does not prove retention or cold restoration.

The workflow sets a masked, random per-run **test-only** token on the tagged
revision (not a personal token or an existing app credential). Authorized
staging service administrators can inspect that revision's configuration.
The runner never uploads the token, payload, job URLs, or jobs as artifacts.
The route is removed on success or failure, including a separate cleanup step;
a hard cancellation can interrupt cleanup. Before retrying, inspect the
dedicated service for a stale `visual-smoke-*` tag; remove that tag only after
confirming its run has ended, and verify the placeholder still serves 100%.
The next run refuses any unexpected existing tag. The revision may remain as
inactive history, and the same Artifact Registry repository retains the
`smoke-*` images; admins can set an appropriate staging-only cleanup policy
separately. Never attach real Foundation content to this service.
