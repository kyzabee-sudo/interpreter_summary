# Drafting scripts with a configured OpenAI model

`draft_script` is an optional MCP tool. It takes printed-page article text
(extracted from the PDF by the caller), title and author, plus an optional
approved voice sample and editorial direction. It returns a ten-row narration
draft, image cues, source page references, review notes, and a Markdown review
table. It does not open files or URLs, search, stage a package, generate
narration, render, publish, or approve anything.

## Configure the server, not the host chat

Set these on an isolated staging service first:

- `SCRIPT_DRAFT_ENABLED=1` (off by default).
- `SCRIPT_OPENAI_API_KEY`: supply a scoped OpenAI project key from the
  server's secret manager. Never put it into a skill, user tool arguments,
  Git, or the chat. An ElevenLabs or ChatGPT workspace token is not this key.
- `SCRIPT_MODEL`: default `gpt-6.3-astra`. Use a model ID approved for this
  project that supports Responses structured outputs and the chosen effort.
  Use a dated snapshot when a supported one is available and strict
  reproducibility is needed; the default alias is not a frozen snapshot.
- `SCRIPT_REASONING_EFFORT`: default `high`. The accepted values are
  `low`, `medium`, `high`, `xhigh`, and `max`; choose one supported by
  the configured model.

`renderer_status.script_drafting` reports local configuration readiness;
it does not prove that the API project can call the model. First run a
synthetic, explicitly approved smoke test on staging. There is no automatic
retry or alternate-model fallback; any retry is a new billable request.
The response reports the requested and provider-reported model identifiers,
reasoning setting, prompt version, and token counts if provided. Model
configuration does not change the host agent's chat model.

## Guide the workspace agent

1. Extract the permitted article text into `source_pages`, using each
   article's printed page number. Send only material needed for the draft.
2. Explain that the selected text and optional approved voice sample go
   to the configured OpenAI project and can incur usage charges. Ask for
   approval before calling `draft_script` with `source_approved: true`.
   The caller is responsible for obtaining real approval; the boolean is
   not a substitute for the host service's action approval.
3. Review the throughline, narration and citations against the PDF. Treat
   image cues as suggestions, not verified assets. If the draft reports
   missing source material, do not silently switch models or proceed.
4. Assemble the renderer package, then use the existing `stage_package`
   approval flow. The draft permission does not authorize voice, rendering
   or publication. Show the complete script and picture sheet before
   asking to render.

The tool sends the request only to OpenAI's Responses API. It accepts
bounded source and sample text (100,000 source characters total and at
most 6,000 output tokens including reasoning), does not supply tools to the
writing model, and uses `store: false`. That setting is not a promise of
zero provider retention; use the project's approved data controls. The
renderer does not log or write source text, voice samples, provider error
bodies, or draft contents to disk in this flow; the host conversation can
retain tool input and output according to its own settings.

For code verification, run `python -m unittest discover -s tests -p
'test_drafting.py'` from this directory. Transport tests use only synthetic
input and a mock API. No API key is required, and no provider calls are made.
