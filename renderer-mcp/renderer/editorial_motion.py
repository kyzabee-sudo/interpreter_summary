"""Frame-only editorial treatments. Never changes scene duration or narration."""
from PIL import Image, ImageDraw

BG = (12, 39, 44)
PANEL = (24, 60, 65)
GOLD = (226, 201, 142)
LEFT = (76, 345, 528, 1190)
RIGHT = (552, 345, 1004, 1190)
DURATIONS = {
    "comparison_bridge": .55, "perspective_shift": .42, "timeline_steps": .42,
    "quote_underline": .65, "quote_isolate": .45, "archive_spotlight": .56,
}


def ease(elapsed, length):
    p = min(max(elapsed / length, 0.), 1.)
    return p*p*(3-2*p)


def _pixels(box, size):
    return [round(v * size[i % 2]) for i,v in enumerate(box)]


def _connector(a, b):
    # Join only the gap between the regions, not their text or images.
    if a[0] > b[0]:
        a,b=b,a
    xgap=b[0]-a[2]
    if a[1] <= b[1]:
        top,bottom=a,b
    else:
        top,bottom=b,a
    ygap=bottom[1]-top[3]
    if xgap >= ygap:
        return (a[2],(a[1]+a[3])//2), (b[0],(b[1]+b[3])//2)
    return ((top[0]+top[2])//2,top[3]), ((bottom[0]+bottom[2])//2,bottom[1])


def custom_frame(base, now, times, steps):
    """Apply a bounded list of approved painting operations, never generated code."""
    out = base.copy()
    instructions = [(step, [_pixels(b,base.size) for b in step["regions"]],
                     ease(now-at,step["duration"])) for step,at in zip(steps,times,strict=True)]
    # Reveals decide which portions of the still can be seen; overlays are painted afterward.
    for step,boxes,p in instructions:
        if step["action"] == "reveal" and p < 1:
            for x0,y0,x1,y1 in boxes:
                edge=round(x0+(x1-x0)*p)
                rem=out.crop((edge,y0,x1,y1))
                if rem.width:
                    # Suppress the unrevealed area, but keep enough context to identify a real source.
                    out.paste(Image.blend(rem,Image.new("RGB",rem.size,BG),.9),(edge,y0))
    d = ImageDraw.Draw(out)
    for step,boxes,p in instructions:
        if p <= 0 or step["action"] == "reveal":
            continue
        if step["action"] == "connect":
            a,b=_connector(*boxes)
            end=[round(x+(y-x)*p) for x,y in zip(a,b)]
            d.line((*a,*end),fill=GOLD,width=5)
            if p == 1:
                d.ellipse((b[0]-5,b[1]-5,b[0]+5,b[1]+5),fill=GOLD)
        else:
            for x0,y0,x1,y1 in boxes:
                if step["action"] == "underline":
                    d.line((x0,y1,round(x0+(x1-x0)*p),y1),fill=GOLD,width=5)
                elif step["action"] == "outline":
                    color=tuple(round(old+(gold-old)*p) for old,gold in zip(out.getpixel((x0,y0)),GOLD))
                    d.rectangle((x0,y0,x1,y1),outline=color,width=4)
    return out


def effect_lengths(name, geometry, count):
    return ([step["duration"] for step in geometry["steps"]] if name == "custom_recipe"
            else [DURATIONS[name]]*count)


def paint(base, name, now, times, geometry):
    """Compose on the 1080x1920 final portrait crop using approved caption times."""
    if name == "custom_recipe":
        return custom_frame(base, now, times, geometry["steps"])
    amount = ease(now-times[0], DURATIONS[name])
    if not amount and name not in ("timeline_steps", "perspective_shift"):
        return base
    im = base.copy()
    d = ImageDraw.Draw(im)
    if name == "comparison_bridge":
        # Keep the marks on the divider, never over the labels or body copy.
        x0, x1, y = 494, 586, 668
        x = round(x0 + (x1-x0)*amount)
        d.line((x0, y, x, y), fill=GOLD, width=6)
        d.ellipse((x0-7, y-7, x0+7, y+7), fill=GOLD)
        if amount == 1:
            d.ellipse((x1-7, y-7, x1+7, y+7), fill=GOLD)
    elif name == "perspective_shift":
        for rect, active in ((LEFT, 1-amount), (RIGHT, amount)):
            x0, y0, x1, y1 = rect
            area = im.crop((x0+3, y0+3, x1-3, y1-3))
            area = Image.blend(area, Image.new("RGB", area.size, PANEL), .25*(1-active))
            im.paste(area, (x0+3, y0+3))
            edge = tuple(round(a+(b-a)*active) for a,b in zip((54,94,98), GOLD))
            d.rounded_rectangle(rect, radius=22, outline=edge, width=5)
    elif name == "timeline_steps":
        for (x0,y0,x1,y1), at in zip(geometry["milestones"], times, strict=True):
            a = ease(now-at, DURATIONS[name])
            if a == 1:
                continue
            area = im.crop((x0,y0,x1,y1))
            im.paste(Image.blend(Image.new("RGB",area.size,BG),area,a),(x0,y0))
    elif name == "quote_underline":
        spans = {}
        for (x0,y0,x1,y1), selected in geometry["words"]:
            if selected:
                a,b,c = spans.get(y0,(x0,x1,y1))
                spans[y0] = min(a,x0), max(b,x1), max(c,y1)
        widths = [b-a for a,b,_ in spans.values()]
        remaining = amount * sum(widths)
        for (a,b,c), width in zip(spans.values(), widths):
            if remaining <= 0:
                break
            d.line((a,c+8,round(a+min(remaining,width)),c+8),fill=GOLD,width=5)
            remaining -= width
    elif name == "quote_isolate":
        for (x0,y0,x1,y1), selected in geometry["words"]:
            if not selected:
                area=im.crop((x0,y0,x1,y1))
                im.paste(Image.blend(area, Image.new("RGB",area.size,PANEL), .54*amount),(x0,y0))
    elif name == "archive_spotlight":
        x0,y0,x1,y1 = [round(v*(base.width if i%2==0 else base.height))
                       for i,v in enumerate(geometry["region"])]
        im = Image.blend(base, Image.new("RGB",base.size,(7,17,18)), .49*amount)
        im.paste(base.crop((x0,y0,x1,y1)),(x0,y0))
        color=tuple(round(a*amount + b*(1-amount)) for a,b in zip(GOLD,base.getpixel((x0,y0))))
        ImageDraw.Draw(im).rectangle((x0,y0,x1,y1),outline=color,width=4)
    else:
        raise ValueError(f"unsupported documentary effect {name!r}")
    return im
