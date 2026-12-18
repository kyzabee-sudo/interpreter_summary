# Foundation-owned renderer maintenance

The published Interpreting Interpreter workspace agent is a **renderer client**,
not a cloud administrator. Give it only an approved Renderer app connection and
the existing script/render approval flow. Do not attach Google Cloud IAM, GitHub
deployment permissions, or provider keys to that agent. A separate private
staging Renderer connection is for maintainers and synthetic tests.

## One-time bootstrap (Foundation GitHub and Google Cloud admins)

1. Decide the intended GitHub owner before binding Cloud trust. The repo is
   currently under Kyler's personal GitHub namespace; use the Foundation's
   permanent namespace when available, or document this as interim. After an
   authorized GitHub transfer, disable the old trust and rebind the owner ID
   and exact workflow reference, then retest. A redirected URL is not a trust
   migration. This PR does not transfer the repo.
2. Provision a Foundation-owned **staging Google Cloud project**, distinct from
   the production project, with billing and enabled Cloud Run, Artifact Registry,
   IAM Credentials, STS, and Secret Manager APIs. Use a staging-only
   Artifact Registry Docker repository called `renderer-staging` in the
   chosen region. Use a separate artifact bucket if storing output; grant only
   the staging runtime identity the required access on that bucket. Use
   synthetic or public inputs for bring-up. Don't copy the production bucket,
   signing keys, OAuth tokens, or ElevenLabs key.
3. Create a dedicated staging runtime service account and an initial Cloud Run
   service named `renderer-mcp-stage` using an approved renderer image. Set
   `PUBLIC_BASE_URL` to **that service's** HTTPS URL once assigned. Set up OAuth
   with staging-specific issuer/audience/signing key and an approved app access
   path, following [DEPLOY.md](DEPLOY.md). Keep app authentication enforced;
   `ALLOW_NO_AUTH` must not be enabled. Use a distinct, restricted Google Gemini
   project/key for staging if enabling drafting. Mount only necessary
   staging secrets as Cloud Run secret references. Leave ElevenLabs absent
   until testing voice is separately required. Never print or send a key in
   ChatGPT, GitHub, or Slack. The preexisting zero-traffic tag on the production
   service is not the durable staging service and is not modified by this plan.
4. Create a **separate, staging-only GitHub deployer** service account. On the
   staging service only, give it Cloud Run Developer; give it Service Account
   User on the staging runtime identity only, and Artifact Registry Writer on
   the staging Docker repository only. Do not grant it Secret Manager Accessor,
   production roles, or project-wide Editor. The runtime identity needs Secret
   Accessor only on the specific staging secrets used. Treat deploy access as
   sensitive even without direct secret access: deployed code runs with the
   runtime identity.
5. Configure [Workload Identity Federation for GitHub Actions](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines)
   in the staging project. Restrict the federation to the Foundation repository's
   immutable owner and repository IDs, protected `refs/heads/main`, GitHub
   environment `renderer-staging`, and the exact trusted workflow ref
   `<owner>/<repo>/.github/workflows/renderer-staging.yml@refs/heads/main`.
   The exact OIDC claims to check are `repository_owner_id`, `repository_id`,
   `ref`, `environment`, and `workflow_ref`. Restrict the principal binding
   on this one deployer accordingly. Do not create a service-account key.
   Protect `main`, this workflow, and the GitHub environment against unreviewed
   edits. If pre-main testing is needed, create and protect
   `renderer-staging-approved` **before** using it (including branch creation,
   updates and deletions); require PR review and disallow bypasses and force
   pushes on both trusted branches. Configure deployment reviewers and prevent self-review if
   supported by the repository plan. If those controls aren't available, keep
   the workflow disabled until an equivalent approval gate is set up.
6. In the GitHub environment `renderer-staging`, set these **non-secret**
   variables: `RENDERER_STAGING_PROJECT`, `RENDERER_PRODUCTION_PROJECT`,
   `RENDERER_STAGING_REGION`, `RENDERER_STAGING_WIF_PROVIDER` (provider resource
   name with project number), and `RENDERER_STAGING_DEPLOYER` (service account
   email). Approve the setup PR and merge after bootstrap. The manual workflow
   is available once on the default branch. Use a reviewed full renderer SHA
   as the input. Build rejects commits not reachable from protected `main`
   or the optional protected `renderer-staging-approved`. The approval reviewer
   checks the full SHA in the run title and build summary before approving the
   deploy job. This workflow changes the existing isolated staging image by
   digest and has no production job, promotion command, or provider calls.

## Verify and hand over

- Check that the runner updates only `renderer-mcp-stage`, and independently
  verify the production revision/traffic are unchanged. Configure a separate
  authenticated staging MCP app in the Foundation workspace. Test the exact
  endpoint from a maintainer's ChatGPT session, not just a browser or public
  health check. Anonymous MCP access must fail. Confirm `renderer_status` and
  the draft's unapproved-input rejection before authorizing a single fictional
  provider test. Don't grant the shared production agent this staging connection.
- Give named primary and backup maintainers GitHub environment reviewer access
  and individual staging OAuth access. Keep the repository, Cloud billing, DNS,
  OAuth client and workspace app under Foundation control. Verify a backup
  can start a new ChatGPT session, open a maintenance PR, request a deploy and
  check staging without the original maintainer's personal chat or credential.
  Do not transfer chat history as an access mechanism.
- Production release or rollback remains a separate, explicitly approved task
  controlled by a Foundation admin. This workflow does not transfer ownership,
  grant production access, or change production routing.
