# Documentary renderer — experimental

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
by default for readability. An optional narrated comparison reveal is described below. They pass through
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

Deferred: artwork inside the animated cards, animated timelines, caption
emphasis, background music, and a separate staging environment.


## v0.2: narrated comparison reveals

Use one animation by default, two only when the second explains a new point.
Replace a shot rather than adding runtime. In a comparison graphic, add:

```json
"animation": {
  "reveal_at": "threw Thomas Paine’s",
  "emphasis_at": "to read it",
  "emphasis": "The Age of Reason"
}
```

The second panel wipes in at the first named caption cue. The optional emphasis
wipes into both panels at a later cue; provide both emphasis fields or neither.
Use unique, ordered phrases wholly inside the same shot. Leave enough time
after each cue to finish the reveal. Use a short editorial emphasis label, not
an invented quotation. The approval sheet shows the final state and labels the
cue phrases. The animated scene uses larger type, a lower caption lane, and an
attribution line above the player-control margin. The photo and static paths
keep their existing captions and layout. Existing audio and TTS cache keys
are not changed by these visual settings. If using an audio override without a
word timing sidecar, check cue placement in playback; timing is estimated.

For acceptance, preview a frame before, during and after the reveal at phone
width, and use the same saved audio comparison. Don't run server transcription
if the test requires zero ElevenLabs calls. Keep this opt-in and staging-only
until classic regression and an ordinary workspace pilot are verified.

## v0.3: choose the effect by editorial purpose

The read-only `list_documentary_effects` MCP tool returns the supported menu and
package shapes. The agent chooses during storyboard drafting; the renderer does
not randomly pick transitions. Start with none or one; use two only for two
different editorial jobs. No effect adds a shot or changes voice text.

| Effect | Use it when |
| --- | --- |
| `comparison_reveal` | The second example completes a parallel (existing `graphic.animation`). |
| `comparison_bridge` | Both sides are already visible and the narration names what they share. |
| `perspective_shift` | The script turns from one side of a contrast or debate to the other. |
| `timeline_steps` | The order of dates, places or steps is the point. The first stays visible; cue the rest individually. |
| `quote_underline` | A few exact, verified words are the evidence. |
| `quote_isolate` | The audience should see the full excerpt before attention narrows to the verified phrase. |
| `archive_spotlight` | A real scan, manuscript or historical photo has a detail worth pointing out. |

Use `graphic.effect = {"name":"quote_underline","cues":["these words"]}` on
a `source_highlight` graphic with an exact `excerpt`, `highlight` and source.
Use one cue for most effects; timelines need one cue per milestone after the first.
Do not combine `graphic.effect` with the legacy `graphic.animation`.
An image-only shot uses `effect = {"name":"archive_spotlight","cues":["the age of reason"],
"region":[0.18,0.12,0.81,0.30]}`. Measure the region in the final static
portrait crop, not the uncropped scan. The picture sheet draws the proposed
region. Check the source, region and caption phrases before approving the render.
The example coordinates are illustrative, not verified for any edition.

Still previews show content and cues, not motion. The renderer resolves exact
timing from saved word alignment when available. It rejects ambiguous/outside-shot
cue phrases at staging and rejects a sequence that will not finish in its shot.
When staging without audio timing, verify the video against spoken cues after the
approved render. Effects remain opt-in, and the draft is not a production rollout.

## v0.4: custom recipe fallback

Prefer an existing effect if one fits. If a visual idea doesn't fit any preset,
the agent can stage one `custom_recipe` per video (it still counts toward the
two-scene cap). This is a per-shot recipe, not executable code or a new global
preset. On an editorial graphic use `graphic.effect`; on an approved static
image put `effect` on the shot. For example, cue an underline below each of two
verified parallel phrases, then cue a connector between them:

```json
{
  "name": "custom_recipe",
  "purpose": "Match the same term within two verified passages; no preset shows both.",
  "cues": ["ask for strength", "echoes isaiah"],
  "steps": [
    {"action":"underline","regions":[[0.19,0.26,0.49,0.31],[0.22,0.44,0.52,0.50]],"duration":0.45},
    {"action":"connect","regions":[[0.19,0.26,0.49,0.31],[0.22,0.44,0.52,0.50]],"duration":0.55}
  ]
}
```

Coordinates above are illustrative only. Each step is a reveal, outline,
underline, or connector with one or two checked regions inside the content
area (connectors require two non-overlapping boxes and a visible gap). Each
step has its own unique approved caption phrase and lasts 0.25–1 second. The
stage handout lists purpose, moves and cues; the contact sheet shows numbered
regions on the final crop. The normal script/picture approval still applies.
Choose no motion when it would distract. When an effect cannot be expressed
with these primitives, describe the idea to the editor rather than asking the
renderer to run code or silently invent a different effect.
