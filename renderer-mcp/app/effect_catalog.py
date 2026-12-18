"""Editorial effect menu and opt-in request schema. No render or network calls."""
from typing import Literal, Annotated
from pydantic import BaseModel, ConfigDict, Field, model_validator

EffectName = Literal[
    "comparison_bridge", "perspective_shift", "timeline_steps",
    "quote_underline", "quote_isolate", "archive_spotlight", "custom_recipe",
]
MENU = {
    "comparison_reveal": ("comparison", "A second example completes a parallel", "Wipe in the second panel, with optional shared emphasis."),
    "comparison_bridge": ("comparison", "Two already-visible ideas share a feature", "Draw a bridge between the two panels."),
    "perspective_shift": ("comparison", "The narration turns from one view to another", "Move the focus from the first panel to the second."),
    "timeline_steps": ("timeline", "Dates or steps are easier to understand in order", "Reveal additional milestones one at a time."),
    "quote_underline": ("source_highlight", "A few exact words carry the argument", "Trace an underline beneath the verified excerpt phrase."),
    "quote_isolate": ("source_highlight", "The context matters before the key words are singled out", "Quiet the rest of the excerpt, without hiding it."),
    "archive_spotlight": ("image", "A real photograph or scan contains a detail viewers need to see", "Dim the surrounding image and frame the approved crop region."),
    "custom_recipe": ("graphic or image", "A specific editorial idea does not fit a preset", "Combine up to three approved, cue-driven moves on one still."),
}


Region = Annotated[list[float], Field(min_length=4, max_length=4)]


def valid_region(box):
    x, y, x1, y1 = box
    return .02 <= x < x1 <= .98 and .02 <= y < y1 <= .60 and x1-x >= .05 and y1-y >= .03


class RecipeStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["reveal", "outline", "underline", "connect"]
    regions: list[Region] = Field(min_length=1, max_length=2, description="One or two left/top/right/bottom boxes in the final portrait crop.")
    duration: float = Field(default=.5, ge=.25, le=1., description="Seconds; does not lengthen the shot.")

    @model_validator(mode="after")
    def check_regions(self):
        if any(not valid_region(box) for box in self.regions):
            raise ValueError("recipe regions must be readable and above the caption band")
        if self.action == "connect" and len(self.regions) != 2:
            raise ValueError("connect needs two regions; its line joins their closest facing sides")
        if len(self.regions) == 2:
            a,b = self.regions
            if min(a[2],b[2]) > max(a[0],b[0]) and min(a[3],b[3]) > max(a[1],b[1]):
                raise ValueError("regions within a move must not overlap")
            if self.action == "connect" and min(a[2],b[2])-max(a[0],b[0]) > -.025 and min(a[3],b[3])-max(a[1],b[1]) > -.025:
                raise ValueError("leave a visible gap for the connector")
        return self


class EditorialEffect(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: EffectName
    cues: list[str] = Field(min_length=1, max_length=3, description="Ordered, unique phrases copied from this shot's on-screen caption.")
    purpose: str | None = Field(default=None, min_length=1, max_length=140, description="custom_recipe only: what this teaches and why no preset fits.")
    steps: list[RecipeStep] | None = Field(default=None, min_length=1, max_length=3, description="custom_recipe only: one move per ordered cue.")
    region: list[float] | None = Field(
        default=None, min_length=4, max_length=4, description="archive_spotlight only: left, top, right, bottom as fractions of the final static 9:16 crop.")

    @model_validator(mode="after")
    def check_fields(self):
        if any(not c or len(c) > 80 for c in self.cues):
            raise ValueError("each effect cue must be 1–80 characters")
        if self.name == "custom_recipe":
            if self.region or not self.purpose or not self.steps or len(self.steps) != len(self.cues):
                raise ValueError("custom_recipe needs an editorial purpose and one step for each cue; put regions inside the steps")
            return self
        if self.purpose is not None or self.steps is not None:
            raise ValueError("purpose and steps are only for custom_recipe")
        if self.name != "timeline_steps" and len(self.cues) != 1:
            raise ValueError("this effect needs exactly one cue")
        if self.name == "archive_spotlight":
            if self.region is None:
                raise ValueError("archive_spotlight needs a normalized region")
            if not valid_region(self.region):
                raise ValueError("spotlight needs a readable region above captions, inside the 9:16 frame")
        elif self.region is not None:
            raise ValueError("region is only for archive_spotlight")
        return self


def catalog():
    return {
        "choice_rule": "First identify what becomes clearer to the viewer. Use none if the image tells the story already; normally use one effect, at most two. Prefer a suitable preset; use at most one custom recipe only when none fit. If a recipe cannot express it, propose the idea to the human or use a still. Don't add runtime or make illustrations look like evidence.",
        "workflow": "Choose an effect when drafting, stage the package, show the script and picture sheet with the cue phrases, and get approval before rendering. The preview is a still, not a timing proof.",
        "custom_recipe_rules": {
            "actions": {"reveal": "uncover a region left to right", "outline": "frame a detail",
                        "underline": "trace beneath a region", "connect": "draw across the gap between two regions"},
            "limits": "One recipe per video, one to three steps, one or two boxes per step, one ordered caption cue per step. Each move lasts 0.25–1 second.",
            "region": "Box coordinates are [left, top, right, bottom] as fractions of the staged 9:16 crop, clear of the caption area.",
        },
        "effects": [
            {"name": name, "requires": kind, "choose_when": best, "result": behavior,
             "input": ({"effect or graphic.effect": {"name":name, "purpose":"<why no preset fits and what the viewer learns>",
                                                    "cues":["<unique caption phrase>"],
                                                    "steps":[{"action":"underline","regions":[[.1,.2,.7,.3]],"duration":.5}]}}
                       if name == "custom_recipe" else {"graphic.animation": {"reveal_at": "<unique caption phrase>"}} if name == "comparison_reveal" else
                       {("effect" if kind == "image" else "graphic.effect"): {
                           "name": name, "cues": (["<one cue per milestone after the first>"] if kind == "timeline" else ["<unique caption phrase>"]),
                           **({"region": ["left", "top", "right", "bottom"]} if kind == "image" else {})}})}
            for name, (kind, best, behavior) in MENU.items()
        ],
    }
