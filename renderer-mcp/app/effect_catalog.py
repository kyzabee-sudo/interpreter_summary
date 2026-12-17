"""Editorial effect menu and opt-in request schema. No render or network calls."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

EffectName = Literal[
    "comparison_bridge", "perspective_shift", "timeline_steps",
    "quote_underline", "quote_isolate", "archive_spotlight",
]
MENU = {
    "comparison_reveal": ("comparison", "A second example completes a parallel", "Wipe in the second panel, with optional shared emphasis."),
    "comparison_bridge": ("comparison", "Two already-visible ideas share a feature", "Draw a bridge between the two panels."),
    "perspective_shift": ("comparison", "The narration turns from one view to another", "Move the focus from the first panel to the second."),
    "timeline_steps": ("timeline", "Dates or steps are easier to understand in order", "Reveal additional milestones one at a time."),
    "quote_underline": ("source_highlight", "A few exact words carry the argument", "Trace an underline beneath the verified excerpt phrase."),
    "quote_isolate": ("source_highlight", "The context matters before the key words are singled out", "Quiet the rest of the excerpt, without hiding it."),
    "archive_spotlight": ("image", "A real photograph or scan contains a detail viewers need to see", "Dim the surrounding image and frame the approved crop region."),
}


class EditorialEffect(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: EffectName
    cues: list[str] = Field(min_length=1, max_length=3, description="Ordered, unique phrases copied from this shot's on-screen caption.")
    region: list[float] | None = Field(
        default=None, min_length=4, max_length=4, description="archive_spotlight only: left, top, right, bottom as fractions of the final static 9:16 crop.")

    @model_validator(mode="after")
    def check_fields(self):
        if any(not c or len(c) > 80 for c in self.cues):
            raise ValueError("each effect cue must be 1–80 characters")
        if self.name != "timeline_steps" and len(self.cues) != 1:
            raise ValueError("this effect needs exactly one cue")
        if self.name == "archive_spotlight":
            if self.region is None:
                raise ValueError("archive_spotlight needs a normalized region")
            x, y, x1, y1 = self.region
            if not (.02 <= x < x1 <= .98 and .02 <= y < y1 <= .60 and x1-x >= .05 and y1-y >= .03):
                raise ValueError("spotlight needs a readable region above captions, inside the 9:16 frame")
        elif self.region is not None:
            raise ValueError("region is only for archive_spotlight")
        return self


def catalog():
    return {
        "choice_rule": "First identify what becomes clearer to the viewer. Use none if the image tells the story already; normally use one effect, at most two. Use different effects only for different editorial purposes. Don't add runtime or make illustrations look like evidence.",
        "workflow": "Choose an effect when drafting, stage the package, show the script and picture sheet with the cue phrases, and get approval before rendering. The preview is a still, not a timing proof.",
        "effects": [
            {"name": name, "requires": kind, "choose_when": best, "result": behavior,
             "input": ({"graphic.animation": {"reveal_at": "<unique caption phrase>"}} if name == "comparison_reveal" else
                       {("effect" if kind == "image" else "graphic.effect"): {
                           "name": name, "cues": (["<one cue per milestone after the first>"] if kind == "timeline" else ["<unique caption phrase>"]),
                           **({"region": ["left", "top", "right", "bottom"]} if kind == "image" else {})}})}
            for name, (kind, best, behavior) in MENU.items()
        ],
    }
