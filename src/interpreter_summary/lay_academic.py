"""Video Script (formerly called the Lay Academic script): a separate document from the main summary.

The on-camera Interpreting Interpreter post is unchanged. This module pulls a
Video Script out of a model response, checks its length and caption
shape, and writes ``<article> - Video Script.docx``.
"""

from __future__ import annotations

import re
from pathlib import Path

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement

from interpreter_summary.export import (
    HEADING_RE,
    VIDEO_WIDTHS,
    _add_body,
    _add_bullet,
    _add_inline,
    _add_quote,
    _add_run,
    _add_title,
    _apply_page_setup,
    _document_from_template,
    _is_separator,
    _is_table_start,
    _set_cell_width,
    _set_table_widths,
    _split_row,
)
from interpreter_summary.length import (
    LAY_CAPTION_LINES,
    LAY_CAPTION_WORDS,
    _SEPARATOR_CELL_RE,
    extract_length_note,
    lay_academic_length_note,
    video_row_count,
)

LAY_DOCX_SUFFIX = " - Video Script"
_OLD_DOCX_SUFFIXES = (" - Lay Academic Script",)

# A heading that opens the separate document. A mention of the words inside
# the main post is not enough; the line has to be the script's own title.
_LAY_START_RE = re.compile(
    r"(?im)^(?:#{1,2}[ \t]+.*\bLay Academic Script\b.*|"
    r"#{1,2}[ \t]+Video Script \(Lay Academic Version\)[ \t]*|"
    # New label: "# <Topic>: Video Script". A bare "## Video Script" is the
    # on-camera table in the main post, so it only counts at level 1 or when a
    # topic comes before it.
    r"#[ \t]+(?:.*\S[ \t]*[:\-\u2013\u2014]?[ \t]*)?Video Script[ \t]*|"
    r"##[ \t]+.*\S[ \t]*[:\-\u2013\u2014][ \t]*Video Script[ \t]*|"
    r"<!--\s*(?:lay-academic-script|video-script)\s*-->)[ \t]*$"
)
_SMALL_WORDS = frozenset(
    "a an the of to and or but in on for with as at by from into over".split()
)
_PAGE_RE = re.compile(r"\b(?:pp?|pages?)\.?\s*\d+", re.IGNORECASE)
_LOCATOR_RE = re.compile(
    r"(?:\[[^\]]+\]\s*)?\(link to\s+[“\"”][^“\"”]+[“\"”];\s*page\s+\d+\)",
    re.IGNORECASE,
)
_SIGNOFF_RE = re.compile(
    r"see you next time|welcome back|like and subscribe|thanks for watching|let me know what you think",
    re.IGNORECASE,
)
_SERIES_RE = re.compile(r"Interpreting\s+Interpreter", re.IGNORECASE)
_CARD_SPLIT_RE = re.compile(r"\s+/\s+")
_NAME_SPLIT_RE = re.compile(r"\b[A-Z][a-z]+\s+/\s+[A-Z]")
_WORD_RE = re.compile(r"[A-Za-z0-9'’]+")
# A Kyler Rasmussen byline is an author credit. The article's own author stays.
_BYLINE_RE = re.compile(
    r"(?i)(?:\s*[,;:\-—–]\s*|\s+)by\s+Kyler\s+Rasmussen\b\.?"
)
_AUTHOR_LINE_RE = re.compile(
    r"(?ix)"
    r"^[ \t]*(?:[-*][ \t]+)?"
    r"(?:(?:end[ \t-]*card|credit|author|byline|written|scripted|narrated|posted|created)"
    r"[ \t]*[:\-—–.][ \t]*)?"
    r"(?:by[ \t]+)?"
    r"Kyler[ \t]+Rasmussen"
    r"\.?[ \t]*$"
)
# Same net as renderer-mcp parse_lay_script: the title page belongs on the outro only.
_TITLE_PAGE_RE = re.compile(
    r"title\s*page|first\s*page|title and abstract|article (?:screenshot|cover|page)",
    re.IGNORECASE,
)
_CUE_NORM_RE = re.compile(r"\W+")


def lay_academic_docx_path(article: str | Path) -> Path:
    """``VV_AA (MmmYY) Author.AI.docx`` → ``… Author - Video Script.docx``."""
    path = Path(article)
    stem = path.name
    for ext in (".docx", ".markdown", ".md", ".pdf"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    if stem.lower().endswith(".ai"):
        stem = stem[:-3]
    for suffix in (LAY_DOCX_SUFFIX, *_OLD_DOCX_SUFFIXES):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    stem = stem.rstrip()
    return path.with_name(f"{stem}{LAY_DOCX_SUFFIX}.docx")


def looks_like_lay_script(markdown: str) -> bool:
    lowered = markdown.lower()
    if "narration (spoken)" in lowered and "on-screen caption" in lowered:
        return True
    if "lay academic script" in lowered and "|" in markdown:
        return True
    # New label: a script titled "# <Topic>: Video Script" that has a table.
    return "|" in markdown and _LAY_START_RE.search(markdown) is not None


def split_lay_academic(markdown: str) -> tuple[str, str]:
    """Return ``(main_post, lay_script)``. The lay half is empty when absent.

    The main Interpreting Interpreter post must not keep this script. A model
    that appends it is split here so the ``.AI.docx`` stays the summary only.
    """
    text = markdown.replace("\r\n", "\n")
    match = _LAY_START_RE.search(text)
    if match is None:
        return text, ""
    main = text[: match.start()].strip()
    lay = text[match.start() :].strip()
    lay = strip_lay_author_credit(lay) if lay else ""
    return (f"{main}\n" if main else ""), lay


def extract_lay_script(raw: str) -> str:
    """Keep a Video Script and drop preamble, or return ''."""
    text, _reason = extract_length_note(raw)
    text = text.replace("\r\n", "\n").strip()
    match = _LAY_START_RE.search(text)
    if match is not None:
        text = text[match.start() :].strip()
    if not looks_like_lay_script(text):
        return ""
    return strip_lay_author_credit(text)


def lay_script_notes(markdown: str) -> list[str]:
    """Heads-up notes for caption shape, page numbers, sign-offs, and image cues.

    Image Sources may cite a page. The script above that section may not.
    The article title page is allowed on the last row only, and an image cue
    may not be repeated on two rows.
    """
    notes: list[str] = []
    region = _script_region(markdown)
    region_without_locators = _LOCATOR_RE.sub("", region)
    if _PAGE_RE.search(region_without_locators):
        notes.append("page number in the script")
    if _SERIES_RE.search(region):
        notes.append("series branding in the script")
    rows = _lay_rows(markdown)
    for index, row in enumerate(rows, start=1):
        narration = row.get("narration", "")
        caption = row.get("caption", "")
        if _SIGNOFF_RE.search(narration):
            notes.append(f"row {index} narration signs off")
        for problem in _caption_problems(caption):
            notes.append(f"row {index} caption {problem}")
    if rows:
        closing = rows[-1].get("narration", "") + " " + rows[-1].get("caption", "")
        if "interpreterfoundation.org" not in closing.lower() and "interpreter foundation" not in closing.lower():
            notes.append("outro does not point to interpreterfoundation.org")
    notes.extend(_image_cue_notes(rows))
    return notes


def lay_script_length_note(markdown: str) -> str:
    return lay_academic_length_note(video_row_count(markdown), lay_script_notes(markdown))


def strip_lay_author_credit(markdown: str) -> str:
    """Remove a Kyler Rasmussen author credit from a lay script.

    The post caption stays ``Interpreting Interpreter: [Title]``. A standalone
    author line on an end card or in the credits is dropped. The article
    author's name is left alone.
    """
    kept: list[str] = []
    for line in markdown.replace("\r\n", "\n").split("\n"):
        if _AUTHOR_LINE_RE.match(line):
            continue
        cleaned = _BYLINE_RE.sub("", line)
        if cleaned != line:
            cleaned = cleaned.rstrip()
        if cleaned != line and not cleaned.strip():
            continue
        kept.append(cleaned)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return f"{text}\n" if text else ""


def lay_academic_to_docx(markdown: str) -> bytes:
    """Write the Video Script with Kyler's template formatting.

    Same theme font, same unbolded bracketed labels, and the same red locator
    colour when a locator is actually present. The title is not given the
    series italic. Caption cards become line breaks. The document has no page
    number field and does not name a script author.
    """
    from io import BytesIO

    markdown = strip_lay_author_credit(markdown)
    document = _document_from_template()
    _apply_page_setup(document)
    # The template names Kyler as creator. This file must not.
    document.core_properties.author = ""
    document.core_properties.last_modified_by = ""

    lines = markdown.replace("\r\n", "\n").split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if line.strip().startswith("<!--"):
            index += 1
            continue
        if _is_table_start(lines, index):
            index = _add_lay_table(document, lines, index)
            continue
        heading = HEADING_RE.match(line.strip())
        if heading:
            level = len(heading.group(1))
            title = heading.group(2).strip()
            if level == 1:
                _add_title(document, title)
            elif level == 2:
                _add_lay_heading(document, title)
            else:
                paragraph = document.add_paragraph()
                _add_inline(paragraph, title, bold=True, italic=True)
            index += 1
            continue
        if line.startswith(">"):
            parts: list[str] = []
            while index < len(lines) and lines[index].startswith(">"):
                body = lines[index][2:] if lines[index].startswith("> ") else lines[index][1:]
                parts.append(body.strip())
                index += 1
            _add_quote(document, " ".join(part for part in parts if part))
            continue
        if line.startswith(("- ", "* ")):
            _add_bullet(document, line[2:].strip())
            index += 1
            continue
        if re.fullmatch(r"(-{3,}|\*{3,})", line.strip()):
            index += 1
            continue
        _add_body(document, line.strip())
        index += 1

    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _script_region(markdown: str) -> str:
    """Title, opening sentence, and table. Not Post Caption or Image Sources."""
    text = markdown.replace("\r\n", "\n")
    cut = len(text)
    for marker in ("## Post Caption", "## Image Sources"):
        found = text.find(marker)
        if found != -1:
            cut = min(cut, found)
    return text[:cut]


def _lay_rows(markdown: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    for raw in markdown.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells and all(_SEPARATOR_CELL_RE.fullmatch(cell.replace(" ", "")) for cell in cells):
            continue
        if header is None:
            header = [cell.lower() for cell in cells]
            continue
        if not any(cells):
            continue
        padded = cells + [""] * max(0, len(header) - len(cells))
        record = {header[index]: padded[index] if index < len(padded) else "" for index in range(len(header))}
        narration = _cell(record, "narration")
        caption = _cell(record, "caption")
        image = _cell(record, "image")
        rows.append({"narration": narration, "caption": caption, "image": image})
    return rows


def _cell(record: dict[str, str], needle: str) -> str:
    for key, value in record.items():
        if needle in key:
            return value
    return ""


def _normalize_image_cue(image: str) -> str:
    return _CUE_NORM_RE.sub(" ", image.lower()).strip()


def _image_cue_notes(rows: list[dict[str, str]]) -> list[str]:
    """Flag a title-page cue off the outro, and a cue reused on two rows."""
    notes: list[str] = []
    if not rows:
        return notes
    last = len(rows)
    for index, row in enumerate(rows, start=1):
        if index != last and _TITLE_PAGE_RE.search(row.get("image", "")):
            notes.append(f"article title page on row {index} (only the last row may use it)")
    groups: dict[str, list[int]] = {}
    for index, row in enumerate(rows, start=1):
        cue = _normalize_image_cue(row.get("image", ""))
        if not cue:
            continue
        groups.setdefault(cue, []).append(index)
    for indexes in groups.values():
        if len(indexes) < 2:
            continue
        listed = ", ".join(str(index) for index in indexes)
        notes.append(f"same image cue on rows {listed}")
    return notes


def _caption_cards(caption: str) -> list[str]:
    return [part.strip() for part in _CARD_SPLIT_RE.split(caption) if part.strip()]


def _caption_lines(card: str) -> list[str]:
    return [part.strip() for part in re.split(r"\s+//\s+", card) if part.strip()]


def _caption_problems(caption: str) -> list[str]:
    problems: list[str] = []
    if _NAME_SPLIT_RE.search(caption):
        problems.append("may split a name")
    for card in _caption_cards(caption):
        lines = _caption_lines(card)
        words = _WORD_RE.findall(card.replace("//", " "))
        if len(words) > LAY_CAPTION_WORDS:
            problems.append(f"has {len(words)} words (about {LAY_CAPTION_WORDS})")
        if len(lines) > LAY_CAPTION_LINES:
            problems.append(f"has {len(lines)} lines (at most {LAY_CAPTION_LINES})")
        for line in lines:
            line_words = _WORD_RE.findall(line)
            if line_words and line_words[-1].lower().strip("'’") in _SMALL_WORDS:
                problems.append(f"ends on “{line_words[-1]}”")
    # One note per problem type keeps the length line readable.
    seen: list[str] = []
    for problem in problems:
        if problem not in seen:
            seen.append(problem)
    return seen


def _add_lay_heading(document, text: str) -> None:
    paragraph = document.add_paragraph()
    if text.lower().startswith("video script"):
        _add_run(paragraph, text, bold=False, italic=True)
    else:
        _add_run(paragraph, text, bold=True, italic=False)


def _add_lay_table(document, lines: list[str], index: int) -> int:
    rows: list[list[str]] = []
    while index < len(lines) and lines[index].lstrip().startswith("|"):
        cells = _split_row(lines[index])
        if not _is_separator(cells):
            rows.append(cells)
        index += 1
    if not rows:
        return index
    columns = max(len(row) for row in rows)
    table = document.add_table(rows=len(rows), cols=columns)
    table.style = "Table Grid"
    widths = _lay_widths(columns)
    _set_table_widths(table, widths)
    caption_at = _caption_column(rows[0])
    for row_index, row in enumerate(rows):
        for col_index in range(columns):
            value = row[col_index] if col_index < len(row) else ""
            cell = table.rows[row_index].cells[col_index]
            paragraph = cell.paragraphs[0]
            if row_index == 0:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                _add_inline(paragraph, value, bold=True, italic=False)
            elif col_index == caption_at:
                _add_caption(paragraph, value)
            else:
                _add_inline(paragraph, value, bold=False, italic=False)
            _set_cell_width(cell, widths[col_index])
    return index


def _caption_column(header: list[str]) -> int | None:
    for index, cell in enumerate(header):
        if "caption" in cell.lower():
            return index
    return None


def _lay_widths(columns: int) -> tuple[int, ...]:
    if columns == 4:
        # #, narration, caption, image. Same total as the on-camera table.
        number, narration, caption, image = 450, 3400, 2850, 2301
        return (number, narration, caption, image)
    if columns == 3:
        return VIDEO_WIDTHS
    total = sum(VIDEO_WIDTHS)
    each = total // max(columns, 1)
    return tuple(each for _ in range(columns))


def _add_caption(paragraph, text: str) -> None:
    """Turn `` / `` cards and `` // `` line breaks into Word line breaks."""
    normalized = text.replace(" // ", "\n")
    pieces = [piece.strip() for piece in re.split(r"\s+/\s+|\n", normalized)]
    pieces = [piece for piece in pieces if piece]
    if not pieces:
        _add_inline(paragraph, "", bold=False, italic=False)
        return
    for offset, piece in enumerate(pieces):
        if offset:
            run = paragraph.add_run()
            run.bold = False
            run.italic = False
            run._r.append(OxmlElement("w:br"))
        _add_inline(paragraph, piece, bold=False, italic=False)
