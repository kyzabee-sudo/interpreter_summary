# Draft scripts with Gemini 4 Neon

The optional `draft_script` (printed-page text) and `draft_script_pdf`
(original text PDF) tools send printed-page article text to the Google Gemini API for a private Interpreting Interpreter draft. It returns
a job ID immediately; the read-only `draft_job_status` tool returns the saved
ten-row script, image cues, printed-page references, usage and editorial checks.
It does not send the original PDF to Gemini, search for pictures, stage a video package,
generate audio, render, publish, or approve anything. ElevenLabs Daniel and the renderer
are unchanged.

## Configure isolated staging first

- `SCRIPT_DRAFT_ENABLED=1` (off by default).
- `SCRIPT_GEMINI_API_KEY`: use an API-restricted key for a Foundation-controlled
  Google Cloud project with Gemini API access and billing approved. Mount it
  from Secret Manager. Never put it into a skill, request, Git, or chat.
  ChatGPT workspace credits and prior OpenAI or ElevenLabs keys do not apply.
- `SCRIPT_MODEL`: the default and supported value is `gemini-4-neon`. Clear an
  old model override before enabling; invalid settings fail closed. The API
  alias is not a dated snapshot. `SCRIPT_REASONING_EFFORT` defaults to `high`
  (`low`, `medium`, `high`, or `xhigh`). The host agent model does not change.

The background worker needs Cloud Run instance-based billing/CPU outside
requests (as with the video renderer) and the existing **private** GCS bucket
with the `jobs/` retention lifecycle and the runtime account's existing object
permissions. Verify those settings on isolated staging before deployment; do
not grant new permissions or configure production for this change. With GCS
configured, storage errors fail closed; authenticated service runs without GCS
cannot start a paid draft. Local unauthenticated mode is only for offline tests.

`renderer_status.script_drafting` checks only local configuration. Verify
actual access with one approved synthetic smoke test before sending real
article text. The tool records the requested model and Google's reported model
version, prompt version, and numeric usage (visible output and thinking tokens
separate when provided). The cap includes thinking; capped responses report
only numeric usage and a matching model version when available, never partial text. An incomplete, blocked, or unexpected-model response
fails closed. No retries, redirects, continuation requests or model fallback.

## Workspace agent instructions

1. Prefer `draft_script_pdf` for the original article PDF: attach one PDF via
   `files`, give the verified first and last printed page numbers, article title
   and author. All physical pages must correspond one-to-one to consecutive
   printed pages. The renderer extracts every page locally using Poppler, does
   not send the PDF itself, rejects count/header conflicts and empty or nearly
   empty extracted pages, and never silently truncates. For scanned, unusual,
   nonconsecutive or mixed front matter, verify OCR and supply `draft_script`
   with explicit printed-page text instead. Use an approved script from a
   different article only if needed as a voice reference.
2. Before invoking, get explicit user approval to send the selected article
   text and any voice sample to Google and incur API usage. Set
   `source_approved: true` only after that approval. Generate a unique random
   UUIDv4 (`request_id`) and keep it in the conversation before the first call.
   Never use an article title or a predictable identifier as the ID. The job
   ID is the same UUID (returned without hyphens). Poll `draft_job_status`
   with that ID and `wait_seconds: 45` until done, including if the initiating
   call timed out. Short status calls never re-invoke Gemini.
   `done` means `result` is the complete validated draft or insufficient-source
   response; `failed` means the saved error, and `unknown` means no durable
   result arrived by the job deadline (32 minutes, including time to save the
   result after the 30-minute provider deadline). Do not submit another paid call after
   a timeout or failure without a new user approval. `expired` is not a retry
   instruction. If the feature is not ready, report the blocker; do not
   substitute another model.
3. Verify the draft against the article. Check quoted language, significant
   claims, attribution and caveats. Present the script for approval and stop
   if this is a draft-only request. Preserve a row-to-claim-and-page map for
   the editor; it stays out of the captions, narration, and renderer parser.
4. When asked to proceed, pass only the normal Video Script inputs to
   `parse_lay_script`, not an extra citation table. Compare parsed row IDs
   and narration against the reviewed copy, and show the otherwise unchanged
   staged script and picture sheet alongside the source map. Get separate
   approval before running the render.

The tool uses the native
[GenerateContent endpoint](https://ai.google.dev/api/generate-content)
with structured JSON, at most 150 source pages, 12,000 characters per page,
and 1,200,000 characters total (100 pages at the per-page limit). Original
PDFs can be up to 50 MiB; extraction is bounded by time and size and requires
Poppler (`pdfinfo`, `pdftotext`, installed in the Docker image). The provider's
actual input/output context and billing still apply; page counts are not token
counts. This is one full-text provider call, not separate billable chunks. The
large PDF route avoids having the agent regenerate huge MCP string arguments. The default
12,000-token generation limit can be omitted with the existing
`SCRIPT_USE_PROVIDER_OUTPUT_LIMIT=1` setting (keeps the provider default).
All approved drafts have a 1,800-second (30-minute) overall provider request
and HTTP inactivity limit, regardless of source size, reasoning, or selected
output cap; a connection may fail promptly instead. Gemini may impose its
own earlier limits or errors, which are reported without automatic retry.
The MCP start request waits only for bounded native file extraction and claim
creation, not Gemini generation. Status reads wait at most 45 seconds before
returning running, independent of the provider deadline. It supplies no tools and no file or cached-content
resources. Do not infer zero retention: review the Foundation's Google
project data controls and the [Gemini API terms](https://ai.google.dev/gemini-api/terms)
before sending private manuscripts. The renderer does not log source text,
draft content, voice samples, secrets, or provider error bodies in this flow.
For provider HTTP errors the tool can return only the HTTP status and a known
Google status or reason code, never the provider message or metadata.

Run `python -m unittest discover -s tests -p 'test_drafting.py'` for transport
and MCP tests with synthetic inputs. No secret or real provider call is needed.

## Private job storage and recovery

Before calling Gemini the server atomically creates `jobs/draft-<id>/claim.json`
in the configured bucket. The claim stores only a keyed fingerprint of the
input and safe job metadata (not manuscript text or voice sample). Duplicate
IDs with identical approved input return the current state/result rather than
calling Gemini again; a mismatched input is rejected. The worker stores a
validated result or sanitized error in `jobs/draft-<id>/result.json` before
reporting `done`/`failed`. Finished drafts and usage are available after an
instance restart for up to seven days; check the private bucket's existing
`jobs/` deletion lifecycle (normally eight days). Never reuse an expired ID.
The job ID is a private capability: share it only in the intended authorized
workspace conversation. Retrieval requires renderer MCP authentication and
the unguessable job ID, not an open listing or public download link. No separate
per-editor identity/ACL is introduced; scope access to authorized workspace
members. Source text is sent only to the approved Gemini call and is not saved
in job storage. The uploaded PDF is temporarily downloaded to an isolated
folder for extraction, then deleted; signed attachment URLs and PDF content
are not logged. The draft result may contain unpublished article information.

A restart or storage failure can leave a claimed job without a result. Such
jobs are reported as `unknown` after their deadline (32 minutes for new
claims, allowing two minutes for result persistence); they are **not resumed or
resubmitted automatically**, since Google may already have billed the request.
Transient result-storage failures may retry the create-only write, never
Gemini generation. Storage errors report a safe blocker instead of claiming
zero usage. Use logs
and actual billing records to investigate; do not print manuscripts or keys.
This is not a guaranteed durable queue for in-flight work: it makes completed
results recoverable and start requests idempotent within retention, rather than
rerunning a possibly paid generation after an instance dies. Keep the same job
ID and continue short status polls while waiting. Cloud Run can stop idle
instances even with instance-based billing; with scale-to-zero, a client that
stops polling for 15 minutes risks losing the in-flight worker. See Google's
[instance-based billing considerations](https://docs.cloud.google.com/run/docs/configuring/billing-settings#instance-based_billing_considerations).
Do not enable minimum instances or a different provider storage/API mode without
separate approval; those change cost or data handling. Existing video
rendering and approval gates are unchanged.

After an approved staging deployment, refresh the staging plugin tools and
agent instructions because both drafting tools require `request_id` and a separate `draft_job_status`
poll. Confirm `renderer_status` advertises the long-source limits and exercise
native PDF attachment handling before a paid test. Only one extracted article
is sent after explicit approval. Run the synthetic offline tests first; then
verify an independently approved paid staging draft, reconnecting/polling by ID
without another Gemini call, before considering production. Do not send a real
article just to check installation.
