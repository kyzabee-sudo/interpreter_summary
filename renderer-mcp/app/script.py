"""Helpers for the staged workflow: Video Script -> package skeleton, the hand-over table, image search."""
import io, re
import httpx
from PIL import Image, ImageDraw, ImageOps
from . import review as RV
from .credits import OWN_CREDIT, is_own_article_material, normalize_credit

_SEP = re.compile(r"^:?-{2,}:?$")
_FILE = re.compile(r"`([^`]+\.(?:png|jpe?g|webp))`", re.I)
_TITLE_SUFFIX = re.compile(r"\s*[:\-\u2013\u2014]?\s*(?:Video\s+Script(?:\s*\(\s*Lay\s+Academic\s+Version\s*\))?|Lay\s+Academic\s+Script)\s*$", re.I)
TITLE_PAGE = re.compile(r"title\s*page|first\s*page|title and abstract|article (?:screenshot|cover|page)", re.I)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_lay_script(markdown: str) -> dict:
    """Turn the Video Script markdown (title, script table, Post Caption, Image Sources) into render_package pieces.
    The title may end in ": Video Script" (current) or ": Lay Academic Script" (older scripts); either suffix is dropped.
    Image cues stay as text: the caller must find a real picture for each one (search_images / attached files)."""
    text = markdown.replace("\r\n", "\n")
    m = re.search(r"^#\s+(.+)$", text, re.M)
    heading = m.group(1).strip() if m else ""
    title = _TITLE_SUFFIX.sub("", heading).strip() or heading   # a heading that is only "Video Script" is kept as is
    header, rows = None, []
    for line in text.split("\n"):
        if not line.strip().startswith("|"): continue
        c = _cells(line)
        if all(_SEP.match(x.replace(" ", "")) for x in c): continue
        if header is None: header = [x.lower() for x in c]; continue
        rec = dict(zip(header, c + [""] * (len(header) - len(c))))
        get = lambda k: next((v for kk, v in rec.items() if k in kk), "")
        nar, cap, img = get("narration") or get("text"), get("caption"), get("image")
        cap = re.sub(r"\s*//\s*", " ", re.sub(r"\s+/\s+", " ", cap)).strip()
        files = _FILE.findall(img)
        rows.append(dict(narration=nar, caption=cap if cap and cap.split() != nar.split() else None, image_cue=img, image_files=files,
                         needs_image=True, title_page_cue=bool(TITLE_PAGE.search(img) or any(TITLE_PAGE.search(f) for f in files))))
    pc = re.search(r"##\s*Post Caption\s*\n+(.+)", text)
    post_caption = pc.group(1).strip() if pc else None
    src = text.split("## Image Sources", 1)[1] if "## Image Sources" in text else ""
    credits = []
    for ln in src.split("\n"):
        mm = re.search(r"Credit:\s*(.+?)\.?\s*$", ln)
        cr = normalize_credit(mm.group(1)) if mm else ""
        if is_own_article_material(ln) and (not cr or not is_own_article_material(cr)) and (not mm or re.search(r"un-?verified|not\s+(?:yet\s+)?verified|unknown|pending|tbd", mm.group(1), re.I)):
            cr = OWN_CREDIT   # the article title page is the Foundation's own material: never "rights unverified"
        if cr and cr not in credits: credits.append(cr)
    warnings = []
    if not rows: warnings.append("no Video Script table rows found")
    tp = [i for i, r in enumerate(rows, 1) if r["title_page_cue"]]
    if len(tp) > 1 or (tp and tp[-1] != len(rows)):
        warnings.append(f"the article title page is the image cue on rows {tp}; it belongs on the last (outro) row only. Every other row needs its own "
                        "topical picture (Joseph Smith Papers, Church History Library, Wikimedia Commons, a figure or quote card from the article)")
    cues = [re.sub(r"\W+", " ", r["image_cue"].lower()).strip() for r in rows]
    dup = sorted({c for c in cues if c and cues.count(c) > 1})
    if dup: warnings.append(f"identical image cues on several rows: {dup[:3]}")
    words = sum(len(r["narration"].split()) for r in rows)
    if rows and not 230 <= words <= 300: warnings.append(f"{words} narration words; the target for a 90-120 s reel is 230-300")
    return dict(title=title[:70], post_caption=post_caption, rows=rows, credits="; ".join(credits)[:320], words=words, warnings=warnings,
                next_step="Find a real picture for every row (search_images, or files the user attached), put it in rows[].image, then call stage_package.")


def handout_markdown(meta: dict, rows: list[dict], refs: dict) -> str:
    """The table Kyler reads before anything is voiced or rendered."""
    esc = lambda t: (t or "").replace("|", "\\|").replace("\n", " ")
    lines = [f"# {meta['title']}: script for approval", "", f"{meta['words']} words, {meta['rows']} rows, about {meta['tts_chars']} voice characters.", "",
             "| # | Narration (spoken) | On-screen caption | Picture(s) |", "| --- | --- | --- | --- |"]
    for row in rows:
        r = row["row"]; shots = []
        for k, (at, what) in enumerate([(None, r.quote or r.image)] + [(s.at, s.quote or s.image) for s in r.extra_shots], 1):
            if hasattr(what, "text"): label = f"quote card: “{what.text[:50]}…”"
            else:
                info = refs[what.strip()]
                label = info.get("graphic_label") or f"{info['name']} ← {what.strip()[:70]}"
                graphic = ([r] + list(r.extra_shots))[k - 1].graphic
                if graphic is not None:
                    if graphic.items:
                        label += " — " + "; ".join(f"{item.label}: {item.detail}" for item in graphic.items)
                    else:
                        label += f" — {graphic.excerpt} (highlight: {graphic.highlight})"
                    if graphic.attribution:
                        label += f" — Source: {graphic.attribution}"
            shot = ([r] + list(r.extra_shots))[k - 1]
            effect = shot.effect or (shot.graphic.effect if shot.graphic else None)
            if effect and effect.name == "custom_recipe":
                beats = "; ".join(f"{j}. {step.action} on “{cue}” ({step.duration:g}s)" for j,(cue,step) in
                                  enumerate(zip(effect.cues,effect.steps,strict=True),1))
                label += f" — Custom: {effect.purpose}. {beats}. Numbered regions shown in picture sheet."
            elif shot.effect:
                label += f" — {effect.name} on “{effect.cues[0]}”; boxed region shown in picture sheet"
            shots.append(f"{k}. {label}" + (f" (from “{at}”)" if at else ""))
        lines.append(f"| {row['i']} | {esc(row['narration'])} | {esc(row['caption'] if row['caption'] != row['narration'] else '')} | {esc('; '.join(shots))} |")
    if meta.get("warnings"): lines += ["", "Warnings: " + "; ".join(meta["warnings"])]
    return "\n".join(lines)


def image_sheet(job, rows: list[dict], refs: dict) -> bytes:
    """Contact sheet of the pictures in shot order, labelled row/shot, for the approval step."""
    tiles = []
    for row in rows:
        r = row["row"]
        for k, shot in enumerate([r, *r.extra_shots], 1):
            if shot.image:
                effect = shot.effect or (shot.graphic.effect if shot.graphic else None)
                lab = f"r{row['i']} s{k}"
                marks = []
                if effect and effect.region:
                    marks = [("",effect.region)]
                elif effect and effect.steps:
                    marks = [(str(i),box) for i,step in enumerate(effect.steps,1) for box in step.regions]
                tiles.append((lab, job / "images" / refs[shot.image.strip()]["name"], marks))
    tw, th, cols = 216, 384, 6; nrows = max(1, -(-len(tiles) // cols))
    sheet = Image.new("RGB", (cols * tw, nrows * (th + 18)), "black"); d = ImageDraw.Draw(sheet)
    for i, (lab, f, marks) in enumerate(tiles):
        im = Image.open(f).convert("RGB")
        if marks:
            im = ImageOps.fit(im, (tw, th))
            d_mark = ImageDraw.Draw(im)
            for number, region in marks:
                box = [round(v*(tw if j%2==0 else th)) for j,v in enumerate(region)]
                d_mark.rectangle(box, outline=(226, 201, 142), width=2)
                if number:
                    x,y=box[:2]
                    d_mark.rectangle((x,y,x+12,y+13),fill=(12,39,44))
                    d_mark.text((x+2,y),number,fill=(226,201,142))
            lab += " custom" if marks[0][0] else " spotlight"
        else:
            im.thumbnail((tw, th))
        x0, y0 = (i % cols) * tw, (i // cols) * (th + 18)
        sheet.paste(im, (x0 + (tw - im.width) // 2, y0 + (th - im.height) // 2)); d.text((x0 + 4, y0 + th + 3), lab, fill="white")
    b = io.BytesIO(); sheet.save(b, "JPEG", quality=78); return b.getvalue()


def search_commons(query: str, limit: int = 8) -> list[dict]:
    """Public Wikimedia Commons image search; returns https image URLs (1600 px wide max) with licence + credit line."""
    r = httpx.get("https://commons.wikimedia.org/w/api.php", timeout=25, headers={"User-Agent": "renderer-mcp/3 (+https://github.com/kyzabee-sudo/interpreter_summary; Interpreter Foundation reel renderer) python-httpx"},
                  params=dict(action="query", format="json", generator="search", gsrsearch=f"{query} filetype:bitmap", gsrnamespace=6, gsrlimit=min(max(limit, 1), 20) * 2,
                              prop="imageinfo", iiprop="url|size|mime|extmetadata", iiurlwidth=1600, iiextmetadatafilter="LicenseShortName|Artist|Credit|ImageDescription|DateTimeOriginal"))
    r.raise_for_status(); pages = sorted((r.json().get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0)); out = []
    strip = lambda h: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", h or "")).strip()
    for p in pages:
        ii = (p.get("imageinfo") or [None])[0]
        if not ii or ii.get("mime") not in ("image/jpeg", "image/png", "image/webp"): continue
        if min(ii.get("width", 0), ii.get("height", 0)) < 600: continue
        md = ii.get("extmetadata", {}); g = lambda k: strip((md.get(k) or {}).get("value", ""))
        out.append(dict(title=p["title"].removeprefix("File:"), image_url=ii.get("thumburl") or ii["url"], width=ii.get("thumbwidth") or ii["width"],
                        height=ii.get("thumbheight") or ii["height"], license=g("LicenseShortName"), description=g("ImageDescription")[:160],
                        credit=("Credit: " + (g("Artist") or g("Credit") or "Wikimedia Commons")[:90] + f", Wikimedia Commons ({g('LicenseShortName') or 'see file page'})"),
                        page_url=ii.get("descriptionurl")))
        if len(out) >= limit: break
    return out

