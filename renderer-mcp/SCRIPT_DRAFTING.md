# Draft scripts with Gemini 4 Neon

The optional `draft_script` tool sends printed-page article text to the
Google Gemini API for a private Interpreting Interpreter draft. It returns
a ten-row script, image cues, printed-page references, and editorial checks.
It does not upload the PDF, search for pictures, stage a job, generate audio,
render, publish, or approve anything. ElevenLabs Daniel and the renderer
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

`renderer_status.script_drafting` checks only local configuration. Verify
actual access with one approved synthetic smoke test before sending real
article text. The tool records the requested model and Google's reported model
version, prompt version, and numeric usage (visible output and thinking tokens
separate when provided). The cap includes thinking; capped responses report
only numeric usage and a matching model version when available, never partial text. An incomplete, blocked, or unexpected-model response
fails closed. No retries, redirects, continuation requests or model fallback.

## Workspace agent instructions

1. Use `draft_script` for API-backed drafting. Extract the permitted article
   text with PDF **printed** page numbers. Use an approved script from a
   different article only if it is needed as a voice reference.
2. Before invoking, get explicit user approval to send the selected article
   text and any voice sample to Google and incur API usage. Set
   `source_approved: true` only after that approval. If the feature is not
   ready or the call fails, report the blocker instead of substituting another
   model.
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
with structured JSON, at most 100,000 article characters and a 12,000-token
generation limit. It supplies no tools and no file or cached-content
resources. Do not infer zero retention: review the Foundation's Google
project data controls and the [Gemini API terms](https://ai.google.dev/gemini-api/terms)
before sending private manuscripts. The renderer does not log source text,
draft content, voice samples, secrets, or provider error bodies in this flow.
For provider HTTP errors the tool can return only the HTTP status and a known
Google status or reason code, never the provider message or metadata.

Run `python -m unittest discover -s tests -p 'test_drafting.py'` for transport
and MCP tests with synthetic inputs. No secret or real provider call is needed.
