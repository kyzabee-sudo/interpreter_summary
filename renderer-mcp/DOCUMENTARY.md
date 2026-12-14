# Documentary renderer — experimental v0.1

Opt in with `package.style = "documentary"`. Classic is the default.
Use a `graphic` instead of an image or quote on any row or extra shot.
This is an editorial visualization, not a historical image. Verify every date,
claim, excerpt and attribution against the article before staging.

## Scene types

- comparison: two items, each with label (44 characters) and detail (115).
- timeline: two to four items in chronological order; dates go in label.
- source_highlight: exact excerpt (300 chars), exact contiguous highlight
  (90 chars, complete tokens including punctuation), mandatory attribution.
- Each needs a heading (65 chars). Optional attribution for comparisons/timelines.

Example row (illustrative Benson comparison; verify wording before publication):

```json
{
  "narration": "Paine emphasized reason rather than revelation.",
  "graphic": {
    "kind": "comparison",
    "heading": "Two approaches to religious knowledge",
    "items": [
      {"label": "Paine", "detail": "Reason and natural philosophy"},
      {"label": "Visionary Christianity", "detail": "Divine revelation"}
    ],
    "attribution": "Editorial summary of RoseAnn Benson's argument"
  }
}
```

Graphics are generated as deterministic 1080x1920 PNGs using bundled Montserrat,
with the lower region left clear for existing captions and logo. They are static
for readability; timed reveals can be prototyped with extra shots, subject to
existing image-variety checks (similar graphics may be flagged). They pass through
normal decoding, staging, approval, and rendering. The approval table includes
their complete text and source; the picture sheet shows the actual graphic.
No TTS calls occur during graphic generation.

## Agent experiment instructions

After checking the source PDF, identify a central question and its payoff.
Write for the ear in a warm, intellectually serious tone. Prioritize evidence
over generic imagery; choose authentic archival pictures, comparisons, timelines
or exact source excerpts according to the argument. Do not invent historical
images or quotes. Do not force a graphic into every row. Review the hook,
logical progression, picture relevance, and source fidelity before staging.
Show the complete storyboard and wait for human approval before start_render.
Keep the article title page for the outro only. Maintain existing credits,
pronunciation, voice, caption and review requirements.

## Tests and rollout

From renderer-mcp with the dependencies and bundled fonts installed:

```sh
python -m unittest discover -s tests -p test_documentary.py
python -m compileall -q app
```

Before any deployment, reconcile the live Cloud Run changes (TTS cache, GCS
storage and end-card credit fixes) with GitHub. Do not overwrite them with the
older repository snapshot. Deploy an isolated staging service or tagged
revision with no production traffic, refresh the test client's MCP schema,
stage a mixed classic/graphic Benson package, inspect the contact sheet,
then render with approved saved audio and run review_render. Repeat with
a Wicke comparison. Confirm unchanged classic renders and cache behavior.

Deferred: actual animated graphics, two-image layouts, caption emphasis,
background music, and a separate staging environment. This first version is a
static graphics proof of concept, not a completed documentary renderer.
