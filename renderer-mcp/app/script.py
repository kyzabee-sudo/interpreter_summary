"""Helpers for the staged workflow: Video Script -> package skeleton, the hand-over table, image search."""
import io, re
import httpx
from PIL import Image, ImageDraw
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
        nar, cap = get("narration") or get("text"), get("caption")
        img = next((v for k, v in rec.items() if "image" in k and "note" not in k), "")
        image_note = next((v for k, v in rec.items() if "image" in k and "note" in k), "")
        cap = re.sub(r"\s*//\s*", " ", re.sub(r"\s+/\s+", " ", cap)).strip()
        files = _FILE.findall(img)
        rows.append(dict(narration=nar, caption=cap if cap and cap.split() != nar.split() else None, image_cue=img, image_files=files,
                         needs_image=True, title_page_cue=bool(TITLE_PAGE.search(img) or any(TITLE_PAGE.search(f) for f in files))))
        if image_note: rows[-1]['image_note'] = image_note
    pc = re.search(r"##\s*Post Caption\s*\n+(.+)", text)
    post_caption = pc.group(1).strip() if pc else None
    source_section = re.search(r"^##[ \t]+Image Sources[ \t]*$([\s\S]*?)(?=^#{1,2}[ \t]|\Z)", text, re.M)
    src = source_section.group(1).strip() if source_section else ""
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
    return dict(title=title[:70], post_caption=post_caption, rows=rows, image_sources=src, credits="; ".join(credits)[:320], words=words, warnings=warnings,
                next_step="Find a real picture for every row (search_images, or files the user attached), put it in rows[].image, then call stage_package.")


def handout_markdown(meta: dict, rows: list[dict], refs: dict) -> str:
    """The table Kyler reads before anything is voiced or rendered."""
    esc = lambda t: (t or "").replace("|", "\\|").replace("\n", " ")
    lines = [f"# {meta['title']}: script for approval", "", f"{meta['words']} words, {meta['rows']} rows, about {meta['tts_chars']} voice characters.", "",
             "| # | Narration (spoken) | On-screen caption | Picture(s) |", "| --- | --- | --- | --- |"]
    notes = []
    for row in rows:
        r = row["row"]; shots = []
        for k, (at, what) in enumerate([(None, r.quote or r.image)] + [(s.at, s.quote or s.image) for s in r.extra_shots], 1):
            if hasattr(what, "text"): label = f"quote card: “{what.text[:50]}…”"
            else: label = f"{refs[what.strip()]['name']} ← {what.strip()[:70]}"
            shots.append(f"{k}. {label}" + (f" (from “{at}”)" if at else ""))
        for k, note in enumerate([r.image_note] + [s.image_note for s in r.extra_shots], 1):
            if note and note.strip():
                notes.append(f"- Row {row['i']}, shot {k}: {" ".join(note.split())}")
        lines.append(f"| {row['i']} | {esc(row['narration'])} | {esc(row['caption'] if row['caption'] != row['narration'] else '')} | {esc('; '.join(shots))} |")
    if notes:
        lines += ["", "## Image notes for the video description (optional; not on screen)", "", *notes]
    if meta.get("warnings"): lines += ["", "Warnings: " + "; ".join(meta["warnings"])]
    return "\n".join(lines)


def image_sheet(job, rows: list[dict], refs: dict) -> bytes:
    """Contact sheet of the pictures in shot order, labelled row/shot, for the approval step."""
    tiles = []
    for row in rows:
        r = row["row"]
        for k, what in enumerate([r.image] + [s.image for s in r.extra_shots], 1):
            if what: tiles.append((f"r{row['i']} s{k}", job / "images" / refs[what.strip()]["name"]))
    tw, th, cols = 216, 384, 6; nrows = max(1, -(-len(tiles) // cols))
    sheet = Image.new("RGB", (cols * tw, nrows * (th + 18)), "black"); d = ImageDraw.Draw(sheet)
    for i, (lab, f) in enumerate(tiles):
        im = Image.open(f).convert("RGB"); im.thumbnail((tw, th)); x0, y0 = (i % cols) * tw, (i // cols) * (th + 18)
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
