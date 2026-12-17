"""Opt-in, deterministic editorial graphics for the existing reel renderer.

No network, user paths, generated historical imagery, or TTS. All text is supplied
by the editorial agent; these cards do not verify historical or scholarly claims.
"""
from __future__ import annotations

import base64
import io
import re
from pathlib import Path
from typing import Literal

from .effect_catalog import EditorialEffect, MENU

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field, model_validator

SIZE = (1080, 1920)
BG = (12, 39, 44)
PANEL = (24, 60, 65)
INK = (245, 242, 235)
DIM = (186, 210, 208)
GOLD = (226, 201, 142)


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=44)
    detail: str = Field(min_length=1, max_length=115)


class Animation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reveal_at: str = Field(min_length=1, max_length=80, description="Unique phrase in the row caption to reveal the second panel.")
    emphasis_at: str | None = Field(default=None, min_length=1, max_length=80, description="Optional later unique caption phrase to reveal shared emphasis.")
    emphasis: str | None = Field(default=None, min_length=1, max_length=36, description="Short editorial label highlighted in both panels, without quotation marks.")

    @model_validator(mode="after")
    def check_pair(self):
        if bool(self.emphasis_at) != bool(self.emphasis):
            raise ValueError("emphasis_at and emphasis must be supplied together")
        return self


class Graphic(BaseModel):
    """Editorial graphic, not a photograph or historical facsimile."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["comparison", "timeline", "source_highlight"]
    heading: str = Field(min_length=1, max_length=65)
    items: list[Item] = Field(default_factory=list, max_length=4)
    excerpt: str | None = Field(default=None, min_length=1, max_length=300)
    highlight: str | None = Field(default=None, min_length=1, max_length=90)
    attribution: str = Field(default="", max_length=140)
    animation: Animation | None = None
    effect: EditorialEffect | None = None

    @model_validator(mode="after")
    def check_content(self):
        if self.effect:
            if self.animation or (self.effect.name != "custom_recipe" and MENU[self.effect.name][0] != self.kind):
                raise ValueError("choose one animation/effect appropriate to the graphic kind")
            if self.effect.name == "timeline_steps" and len(self.effect.cues) != len(self.items) - 1:
                raise ValueError("timeline_steps needs one cue per milestone after the first")
        if self.animation and self.kind != "comparison":
            raise ValueError("animation is only supported for comparison graphics")
        if self.kind == "source_highlight":
            if self.items or not self.excerpt or not self.highlight or not self.attribution:
                raise ValueError("source_highlight needs excerpt, highlight and attribution; no items")
            if self.excerpt.count(self.highlight) != 1:
                raise ValueError("highlight must occur exactly once, verbatim, in excerpt")
            start = self.excerpt.index(self.highlight)
            end = start + len(self.highlight)
            if (start and not self.excerpt[start - 1].isspace()) or (end < len(self.excerpt) and not self.excerpt[end].isspace()):
                raise ValueError("highlight must contain complete whitespace-delimited tokens, including adjacent punctuation")
        else:
            if self.excerpt is not None or self.highlight is not None:
                raise ValueError("excerpt and highlight are only for source_highlight")
            if self.kind == "comparison" and len(self.items) != 2:
                raise ValueError("comparison needs exactly two items")
            if self.kind == "timeline" and not 2 <= len(self.items) <= 4:
                raise ValueError("timeline needs two to four items")
        return self


def compose(graphic: Graphic, font_path: Path, geometry: dict | None = None) -> bytes:
    """Create a full 9:16 PNG; optionally return cue geometry for the renderer."""
    im = Image.new("RGB", SIZE, BG)
    d = ImageDraw.Draw(im)

    def font(size, weight="Regular"):
        f = ImageFont.truetype(str(font_path), size)
        try:
            f.set_variation_by_name(weight)
        except (OSError, ValueError):
            pass
        return f

    def wrap(text, f, width):
        lines, line = [], ""
        for word in text.split():
            if d.textlength(word, font=f) > width:
                return None
            candidate = (line + " " + word).strip()
            if d.textlength(candidate, font=f) > width:
                lines.append(line)
                line = word
            else:
                line = candidate
        if line:
            lines.append(line)
        return lines

    def fit(text, box, start, minimum, weight="Regular", color=INK):
        x, y, w, h = box
        for size in range(start, minimum - 1, -2):
            f = font(size, weight)
            lines = wrap(text, f, w)
            step = int(size * 1.28)
            if lines and step * len(lines) <= h:
                for i, line in enumerate(lines):
                    d.text((x, y + i * step), line, font=f, fill=color, anchor="lt")
                return
        raise ValueError("graphic text does not fit: shorten heading, label or detail")

    def panel(box):
        d.rounded_rectangle(box, radius=22, fill=PANEL, outline=(54, 94, 98), width=2)

    names = {"comparison": "COMPARE", "timeline": "TIMELINE", "source_highlight": "SOURCE EXCERPT"}
    d.text((76, 96), names[graphic.kind], font=font(34, "SemiBold"), fill=GOLD, anchor="lt")
    d.rectangle((76, 155, 1004, 158), fill=GOLD)
    fit(graphic.heading, (76, 185, 928, 145), 60, 42, "SemiBold")
    animated = bool(graphic.animation or graphic.effect)
    bottom = 1190 if animated else 1055 if graphic.attribution and graphic.kind != "source_highlight" else 1135

    if graphic.kind == "comparison" and animated:
        for i, item in enumerate(graphic.items):
            x = 76 + 476 * i
            panel((x, 345, x + 452, 1190))
            d.text((x + 32, 406), f"0{i + 1}", font=font(36, "SemiBold"), fill=GOLD, anchor="lt")
            fit(item.label, (x + 32, 485, 388, 170), 60, 42, "SemiBold")
            d.line((x + 32, 668, x + 420, 668), fill=GOLD, width=3)
            fit(item.detail, (x + 32, 726, 388, 272), 44, 36)
            if graphic.animation and graphic.animation.emphasis:
                d.rounded_rectangle((x + 26, 1040, x + 426, 1150), radius=14, fill=GOLD)
                fit(graphic.animation.emphasis, (x + 46, 1059, 360, 76), 36, 28, "SemiBold", BG)
    elif graphic.kind == "comparison":
        for i, item in enumerate(graphic.items):
            x = 76 + 476 * i
            panel((x, 345, x + 452, bottom))
            fit(item.label, (x + 28, 390, 396, 160), 48, 34, "SemiBold", GOLD)
            d.line((x + 28, 575, x + 424, 575), fill=DIM, width=2)
            fit(item.detail, (x + 28, 620, 396, bottom - 655), 43, 32)
    elif graphic.kind == "timeline":
        gap = 14
        height = (bottom - 345 - gap * (len(graphic.items) - 1)) // len(graphic.items)
        d.line((108, 365, 108, bottom - 20), fill=GOLD, width=4)
        if geometry is not None:
            geometry["milestones"] = [[90, 345 + i*(height+gap), 1006, 345 + i*(height+gap) + height + gap - 1]
                                      for i in range(1, len(graphic.items))]
        for i, item in enumerate(graphic.items):
            y = 345 + i * (height + gap)
            d.ellipse((98, y + 35, 118, y + 55), fill=GOLD)
            panel((144, y, 1004, y + height))
            fit(item.label, (170, y + 23, 808, 46), 36, 28, "SemiBold", GOLD)
            fit(item.detail, (170, y + 77, 808, height - 91), 39, 30)
    else:
        panel((76, 345, 1004, 1135))
        excerpt = graphic.excerpt
        a = excerpt.index(graphic.highlight)
        b = a + len(graphic.highlight)
        words = [(m.group(), m.start() < b and m.end() > a) for m in re.finditer(r"\S+", excerpt)]
        for size in range(52, 29, -2):
            f = font(size)
            step = int(size * 1.36)
            lines, line, width = [], [], 0
            for word, highlighted in words:
                ww = d.textlength(word, font=f)
                space = d.textlength(" ", font=f) if line else 0
                if ww > 856:
                    break
                if line and width + space + ww > 856:
                    lines.append(line)
                    line, width, space = [], 0, 0
                line.append((word, highlighted))
                width += space + ww
            else:
                if line:
                    lines.append(line)
                if len(lines) * step <= 510:
                    for i, tokens in enumerate(lines):
                        x = 112
                        for word, highlighted in tokens:
                            y = 391 + i * step
                            d.text((x, y), word, font=f, fill=GOLD if highlighted and not animated else INK, anchor="lt")
                            if geometry is not None:
                                bounds = [round(v) for v in d.textbbox((x, y), word, font=f, anchor="lt")]
                                geometry.setdefault("words", []).append([bounds, highlighted])
                            x += d.textlength(word + " ", font=f)
                    break
                continue
            continue
        else:
            raise ValueError("source excerpt does not fit; shorten it")
        if not animated:
            d.line((112, 925, 968, 925), fill=DIM, width=2)
            fit(graphic.attribution, (112, 955, 856, 140), 34, 28, "SemiBold", DIM)

    if graphic.attribution and (animated or graphic.kind != "source_highlight"):
        if animated:
            fit(graphic.attribution, (76, 1540, 804, 120), 36, 32, "Regular", DIM)
        else:
            fit(graphic.attribution, (76, 1080, 928, 88), 30, 26, "Regular", DIM)
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue()


def materialize_package(package, font_path: Path):
    """Return a copy plus labels for generated images. Old packages are unchanged.

    Deliberately pass cards through the normal image decoder, shot variety,
    preview and renderer. Static motion keeps labels within the caption-safe area.
    """
    graphics = [s for row in package.rows for s in [row, *row.extra_shots] if s.graphic is not None]
    if not graphics:
        return package, {}
    if len(package.rows) > 20 or any(len(row.extra_shots) > 3 for row in package.rows) or len(graphics) > 30:
        raise ValueError("documentary package exceeds row or shot limits")
    if package.style != "documentary":
        raise ValueError("graphic requires explicit package.style='documentary'")
    pkg = package.model_copy(deep=True)
    labels = {}
    for row in pkg.rows:
        for shot in [row, *row.extra_shots]:
            if shot.graphic is None:
                continue
            if shot.image is not None or shot.quote is not None:
                raise ValueError("give exactly one of image, quote or graphic")
            if shot.motion not in (None, "static"):
                raise ValueError("documentary graphics use static motion to protect text")
            g = shot.graphic
            data = compose(g, font_path)
            if len(data) > 2 * 2**20:
                raise ValueError("graphic exceeds 2 MB")
            shot.image = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
            shot.motion = "static"
            labels[shot.image] = f"{g.kind.replace('_', ' ')}: {g.heading}"
            if g.animation:
                labels[shot.image] += f" (second panel at: {g.animation.reveal_at}"
                if g.animation.emphasis_at:
                    labels[shot.image] += f"; shared highlight at: {g.animation.emphasis_at}"
                labels[shot.image] += ")"
            if g.effect:
                labels[shot.image] += f" ({g.effect.name}: {' → '.join(g.effect.cues)})"
    return pkg, labels

