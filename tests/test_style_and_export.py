import zipfile
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

from interpreter_summary.export import (
    markdown_to_docx,
    parse_sections,
    strip_preamble,
    strip_reflection_section,
    strip_video_script_section,
)
from interpreter_summary.length import (
    closing_quote_length_note,
    extract_length_note,
    length_hint,
    qa_length_note,
    question_count,
    summary_length_note,
    summary_prose,
    summary_word_target,
    takeaway_length_note,
    video_length_note,
    video_row_count,
)
from interpreter_summary.locators import locator_count, verify_locators
from interpreter_summary.pdf_utils import PdfCorpus, PdfPage, normalize_for_match, readable_text
from interpreter_summary.prompts import SYSTEM_PROMPT, build_user_prompt, default_system_prompt
from interpreter_summary.quotes import verify_quotes
from interpreter_summary.samples import SAMPLE_SUMMARY_MARKDOWN
from interpreter_summary.style import load_style_text


def test_system_prompt_requires_current_format():
    lowered = SYSTEM_PROMPT.lower()
    assert "The Takeaway" in SYSTEM_PROMPT
    assert "The Q&A" in SYSTEM_PROMPT
    assert "The Summary" in SYSTEM_PROMPT
    assert "Video Script" in SYSTEM_PROMPT
    assert "Do not write a Reflection" in SYSTEM_PROMPT
    assert "see you next time" in lowered
    assert "exactly three" in lowered
    assert "printed journal page" in lowered
    assert "viewer" in lowered
    assert "verbatim" in lowered
    assert "briefing" in lowered
    assert "cheerleader" in lowered
    assert "20–35" in SYSTEM_PROMPT or "20-35" in SYSTEM_PROMPT
    assert "35–70" in SYSTEM_PROMPT or "35-70" in SYSTEM_PROMPT
    assert "what structure does he propose" in lowered
    assert "article’s abstract" in SYSTEM_PROMPT or "article's abstract" in lowered
    assert "do not repeat" in lowered
    assert "hagoth" not in lowered
    assert "length-note" in SYSTEM_PROMPT
    assert "scales with article length" in lowered
    assert "briefly summarizing" in lowered
    assert "fragment w" in lowered
    assert "output only the post" in lowered
    assert "never bold bracketed labels" in lowered
    assert "throat-clearing" in lowered
    assert "delve" in lowered
    assert "chatbot" in lowered
    assert "boilerplate" in lowered
    assert "mislocates" in lowered
    assert "en dash" in lowered
    assert "curly" in lowered
    assert "some scholars" in lowered
    assert "hedging" in lowered
    assert "five-part chiasm" in lowered
    assert "locator parentheticals" in lowered
    assert "exactly 10 rows" in lowered
    assert "9–12" in SYSTEM_PROMPT or "9-12" in SYSTEM_PROMPT
    assert "quoted catchphrase" in lowered
    assert "curious-reader" in lowered
    assert "link to author page" in lowered
    assert "do not invent a url" in lowered
    assert "month d, yyyy" in lowered
    assert "same covenant" in lowered
    assert "descriptive title" in lowered
    assert "punchy title" not in lowered
    assert "clipped fragments" in lowered
    assert "page-scaled band" in lowered


def test_style_guide_teaches_current_voice():
    guide = load_style_text()
    lowered = guide.lower()
    assert "briefing" in lowered
    assert "cheerleader" in lowered
    assert "On Abstracting Thought" in guide
    assert "The Q&A" in guide
    assert "Video Script" in guide
    assert "see you next time" in lowered
    assert "Do not write a Reflection" in guide
    assert "In this article" in guide
    assert "200–330" in guide or "200-330" in guide
    assert "450–750" in guide or "450-750" in guide
    assert "20–35" in guide or "20-35" in guide
    assert "35–70" in guide or "35-70" in guide
    assert "60–125" in guide or "60-125" in guide
    assert "length-note" in lowered
    assert "bowen" in lowered
    assert "briefly summarizing" in lowered
    assert "the clerk who wrote fragment w" in lowered
    assert "hagoth" not in lowered
    assert "what structure does he propose" in lowered
    assert "abstract" in lowered
    assert "no preamble" in lowered
    assert "Clarity first" in guide
    assert "sheds light" in guide
    assert "Banned habits" in guide
    assert "green cacao" in lowered
    assert "plain" in lowered
    assert "Alma 63" in guide
    assert "Title page" in guide
    assert "Bold it." not in guide
    assert "Never bold bracketed words" in guide
    assert "mislocates" in lowered
    assert "en dash" in lowered
    assert "some scholars" in lowered
    assert "parenthetical" in lowered
    assert "exactly 10 rows" in lowered
    assert "9–12" in guide or "9-12" in guide
    assert "quoted catchphrase" in lowered
    assert "curious-reader" in lowered
    assert "link to author page" in lowered
    assert "do not invent a url" in lowered
    assert "sealing unrelated individuals to church leaders" in lowered
    assert "proxy work and adoption" in lowered
    assert "same covenant" in lowered
    assert "descriptive title" in lowered
    assert "short punchy title" not in lowered
    assert "200–330" in guide and "450–750" in guide


def test_user_prompt_includes_style_and_asks_for_video_script():
    prompt = build_user_prompt(
        "House style goes here",
        extra_instructions="Keep it short.",
        pagination_hint="Printed journal pages are 425–450.",
        length_hint_text="The Summary: about 450–900 words.",
    )
    assert "House style goes here" in prompt
    assert "Video Script" in prompt
    assert "Do not write a Reflection" in prompt
    assert "Do not include a video script" not in prompt
    assert "Keep it short." in prompt
    assert "Printed journal pages are 425–450." in prompt
    assert "The Summary: about 450–900 words." in prompt


def test_no_video_script_mode_omits_the_on_camera_table_from_the_prompt():
    assert default_system_prompt() == SYSTEM_PROMPT
    assert "## The Summary\n\n## Video Script\n\n" in SYSTEM_PROMPT
    assert "The last row’s Text ends with" in SYSTEM_PROMPT
    assert "see you next time" in length_hint(8)

    system = default_system_prompt(include_video_script=False)
    assert "Do not write an on-camera Video Script" in system
    assert "The last row’s Text ends with" not in system
    assert "## The Summary\n\n## Video Script\n\n" not in system
    assert "Narration (spoken)" in system
    assert "separate narration script" in system

    user = build_user_prompt(include_video_script=False)
    assert "and a Video Script table" not in user
    assert "5. **Video Script**" not in user
    assert "The clerk who wrote Fragment W" not in user
    assert "The sentence must end" not in user
    assert "Do not write an on-camera Video Script" in user
    assert "Narration (spoken)" in user
    assert "Do not append a Video Script" in user

    hinted = length_hint(8, include_video_script=False)
    assert "Video script: about 10 rows" not in hinted
    assert 'The last row ends with "and I\'ll see you next time."' not in hinted
    assert "Do not write an on-camera Video Script table" in hinted
    assert "separate narration script" in hinted
    assert "After The Summary, add one HTML comment" in hinted

    stripped = strip_video_script_section(SAMPLE_SUMMARY_MARKDOWN)
    assert "The Takeaway" in stripped
    assert "## Video Script" not in stripped
    assert "see you next time" not in stripped
    kept = strip_video_script_section(
        stripped.rstrip() + "\n\n## Video Script (Lay Academic Version)\n\nkept\n"
    )
    assert "Lay Academic Version" in kept
    assert "kept" in kept

    readme = Path(__file__).resolve().parents[1].joinpath("README.md").read_text(encoding="utf-8")
    workflow = Path(__file__).resolve().parents[1].joinpath("docs", "chatgpt-workflow.md").read_text(encoding="utf-8")
    renderer = Path(__file__).resolve().parents[1].joinpath("renderer-mcp", "README.md").read_text(encoding="utf-8")
    for text in (readme, workflow, renderer):
        assert "--no-video-script" in text
        assert "render_package" in text
    assert "include_video_script=False" in readme
    assert "Narration (spoken)" in workflow


def _qa(answers: list[int], *, extra_question: bool = False) -> str:
    parts = []
    for index, words in enumerate(answers, start=1):
        parts.append(f"### Question {index}?\n\n" + " ".join(["word"] * words))
    if extra_question:
        parts.append("### And a fourth?\n\n" + " ".join(["word"] * 40))
    return "\n\n".join(parts)


def test_summary_word_targets_scale_with_pages_and_tighten_on_body_words():
    assert summary_word_target(8) == (200, 330, 400)
    assert summary_word_target(12) == (200, 330, 400)
    assert summary_word_target(16) == (330, 500, 650)
    assert summary_word_target(24) == (330, 500, 650)
    assert summary_word_target(26) == (380, 620, 800)
    assert summary_word_target(40) == (380, 620, 800)
    assert summary_word_target(42) == (450, 750, 950)
    assert summary_word_target(82) == (450, 750, 950)
    # Figure-heavy or note-heavy: body words select the shorter band.
    assert summary_word_target(60, 9236) == (380, 620, 800)
    assert summary_word_target(48, 7538) == (330, 500, 650)
    # Squire 70_04: 16 pages and ~5.8k body words stay on the page band.
    assert summary_word_target(16, 5780) == (330, 500, 650)
    # A denser text does not raise the page band.
    assert summary_word_target(24, 8488) == (330, 500, 650)
    # A thin extract is ignored.
    assert summary_word_target(30, 80) == (380, 620, 800)
    hint = length_hint(26, printed_start=425, printed_end=450, body_words=9000)
    assert "26 PDF pages" in hint
    assert "380–620" in hint
    assert "20–35" in hint
    assert "35–70" in hint
    assert "60–125" in hint
    assert "printed 425–450" in hint
    assert "three questions" in hint
    assert "length-note" in hint
    assert "Squire" in hint
    assert "see you next time" in hint
    assert "exactly 10 rows" in hint
    assert "20–35" in hint
    assert "380–620" in hint
    assert "parenthetical" in hint
    assert "en dash" in hint
    assert "no preamble" in hint
    assert "Do not write a Reflection" in hint
    note = summary_length_note(849, 16)
    assert "over max" in note
    assert "no reason given" in note
    assert "before the closing quote" in note
    assert "13–24 pages" in note
    on_target = summary_length_note(450, 16)
    assert "on target" in on_target
    assert "before the closing quote" in on_target
    assert "long" in summary_length_note(600, 16)
    assert "short" in summary_length_note(328, 16)
    justified = summary_length_note(
        328,
        16,
        justification="literary-structure study of one chapter, like Squire on Alma 63",
    )
    assert "heads-up" in justified
    assert "over max" not in justified
    assert "literary-structure" in justified
    assert "heads-up" in summary_length_note(
        1101,
        24,
        justification="nine parallel points, about 100 words each",
    )
    assert "on target" in qa_length_note(_qa([40, 55, 48]))
    assert "short" in qa_length_note(_qa([40, 20, 48]))
    assert "long" in qa_length_note(_qa([40, 80, 48]))
    assert "over max" in qa_length_note(_qa([40, 95, 48]))
    assert "3 questions" in qa_length_note(_qa([40, 55, 48]))
    assert "expected 3" in qa_length_note(_qa([40, 55, 48], extra_question=True))
    assert "on target" in takeaway_length_note(28)
    assert "long" in takeaway_length_note(40)
    assert "over max" in takeaway_length_note(50)
    assert "short" in takeaway_length_note(12)
    assert "on target" in closing_quote_length_note(90)
    assert "long" in closing_quote_length_note(130)
    assert "short" in closing_quote_length_note(40)
    assert "over max" in closing_quote_length_note(150)
    assert "on target" in video_length_note(10)
    assert "short" in video_length_note(4)


def test_question_and_video_counts():
    assert question_count(SAMPLE_SUMMARY_MARKDOWN) == 3
    sections = parse_sections(SAMPLE_SUMMARY_MARKDOWN)
    assert video_row_count(sections["video_script"]) == 10


def test_parse_sections_for_current_format():
    sections = parse_sections(SAMPLE_SUMMARY_MARKDOWN)
    assert sections["title"] == "Interpreting Interpreter: Tokens, Not Tonnage"
    assert sections["intro"] == ""
    assert sections["takeaway"].startswith("Scholar argues")
    assert "Fragment W" in sections["qa"]
    assert "warehouse fragment" in sections["summary"]
    assert "see you next time" in sections["video_script"]
    assert "reflection" not in sections
    assert locator_count(SAMPLE_SUMMARY_MARKDOWN) == 7
    assert locator_count('[Lamanite politics] (link to “The present article”; page 426)') == 1
    assert locator_count('**[The verb]** (link to "Three features"; page 2)') == 1


def test_summary_prose_drops_closing_quote_before_the_word_count():
    summary = """
In this article, Derek J. Squire continues to mine Alma.

As Squire concludes (link to "Why does any"; page 83):

> Alma 63 could easily have been written without all the bells and whistles.
"""
    prose = summary_prose(summary)
    assert "mine Alma" in prose
    assert "bells and whistles" not in prose
    assert "As Squire concludes" in prose


def test_extract_length_note_leaves_the_post_and_keeps_the_reason():
    raw = (
        "# Interpreting Interpreter: Alma 63\n\n"
        "## The Takeaway\n\n"
        "Squire outlines a chiasm.\n\n"
        "<!-- length-note: below the band because this is a literary-structure study of one chapter -->\n"
    )
    cleaned, reason = extract_length_note(raw)
    assert "length-note" not in cleaned
    assert cleaned.startswith("# Interpreting Interpreter: Alma 63")
    assert reason is not None
    assert "literary-structure" in reason
    headed = raw + "\n## Length note\n\nAbove the band because of nine parallels.\n"
    cleaned, reason = extract_length_note(headed)
    assert "## Length note" not in cleaned
    assert "nine parallels" in (reason or "")


def test_readable_text_rejoins_line_break_hyphenation():
    assert readable_text("writ -\nten") == "written"
    assert readable_text("writ-\nten") == "written"
    assert readable_text("sophisti -\ncated") == "sophisticated"
    assert readable_text("thirty-seventh") == "thirty-seventh"
    assert readable_text("“written”") == '"written"'
    assert readable_text("hand —the") == "hand-the"
    assert readable_text("hand — the") == "hand-the"
    assert normalize_for_match("Hand — The") == normalize_for_match("hand-the")


def test_strip_preamble_cuts_chatter_glued_to_the_title():
    raw = (
        "I'll pull exact paragraph openings, printed pages, and the closing quotation."
        "# Interpreting Interpreter: Alma 63\n\n"
        "## The Takeaway\n\n"
        "Squire outlines a chiasm in Alma 63.\n"
    )
    cleaned = strip_preamble(raw)
    assert cleaned.startswith("# Interpreting Interpreter: Alma 63")
    assert "I'll pull" not in cleaned
    sections = parse_sections(cleaned)
    assert sections["title"] == "Interpreting Interpreter: Alma 63"
    document = Document(BytesIO(markdown_to_docx(cleaned)))
    assert "I'll pull" not in document.paragraphs[0].text
    assert document.paragraphs[0].text.lstrip().startswith("Interpreting Interpreter: Alma 63")

    lined = "I'll pull exact paragraph openings.\n\n# Interpreting Interpreter: Alma 63\n"
    assert strip_preamble(lined).startswith("# Interpreting Interpreter: Alma 63")
    numbered = "Look at page # 1 first.# Interpreting Interpreter: Alma 63\n\n## The Takeaway\n\nSquire outlines it.\n"
    assert strip_preamble(numbered).startswith("# Interpreting Interpreter: Alma 63")


def test_strip_reflection_section_drops_retired_block():
    text = """
## The Summary

Keep the summary.

## The Reflection

I like the caution.

## Video Script

Keep the script.
"""
    stripped = strip_reflection_section(text)
    assert "Keep the summary" in stripped
    assert "I like the caution" not in stripped
    assert "The Reflection" not in stripped
    assert "Keep the script" in stripped


def test_markdown_to_docx_matches_template_shape():
    data = markdown_to_docx(SAMPLE_SUMMARY_MARKDOWN)
    document = Document(BytesIO(data))
    paragraphs = [paragraph.text for paragraph in document.paragraphs]
    assert paragraphs[0].lstrip().startswith("Interpreting Interpreter: Tokens, Not Tonnage")
    title = document.paragraphs[0]
    title_runs = title.runs
    assert title_runs[0].text == " "
    assert title.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert document.paragraphs[1].text == ""
    assert any(run.italic and run.text == "Interpreter" for run in title_runs)
    assert any(run.bold and run.font.size and run.font.size.pt == 16 for run in title_runs)
    assert "The Takeaway" in paragraphs
    assert "The Q&A" in paragraphs
    assert "The Summary" in paragraphs
    assert "Video Script" in paragraphs
    assert "The Reflection" not in paragraphs
    assert "TITLE" not in "\n".join(paragraphs)
    assert "[Author]" not in "\n".join(paragraphs)
    assert "Question 1" not in "\n".join(paragraphs)
    question = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith("What is Fragment"))
    assert all((run.bold and run.italic) for run in question.runs if run.text.strip())
    takeaway = next(paragraph for paragraph in document.paragraphs if paragraph.text == "The Takeaway")
    assert takeaway.paragraph_format.space_before is None
    assert takeaway.paragraph_format.space_after is None
    assert all(run.bold and not run.italic for run in takeaway.runs if run.text.strip())
    video = next(paragraph for paragraph in document.paragraphs if paragraph.text == "Video Script")
    assert all(run.italic and not run.bold for run in video.runs if run.text.strip())
    quote = next(paragraph for paragraph in document.paragraphs if "memorializes a promise" in paragraph.text)
    assert quote.paragraph_format.left_indent.twips == 720
    assert quote.paragraph_format.space_after.pt == 0
    assert len(document.tables) == 1
    table = document.tables[0]
    assert [cell.text for cell in table.rows[0].cells] == ["#", "Text", "Image"]
    assert len(table.rows) == 11
    assert "see you next time" in table.rows[-1].cells[1].text
    assert table.rows[-1].cells[2].text == "Title page"
    header = table.rows[0].cells[0].paragraphs[0]
    assert header.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert all(run.bold for run in header.runs if run.text.strip())
    bullet = next(paragraph for paragraph in document.paragraphs if "[The verb]" in paragraph.text)
    assert bullet.style.name == "List Paragraph"
    num_pr = bullet._p.find(qn("w:pPr")).find(qn("w:numPr"))
    assert num_pr.find(qn("w:ilvl")).get(qn("w:val")) == "0"
    assert num_pr.find(qn("w:numId")).get(qn("w:val")) == "1"
    label = next(run for run in bullet.runs if run.text.startswith("[The verb]"))
    assert not label.bold
    assert str(label.font.color.rgb) == "FF0000"
    assert "\u201cThree features\u201d" in label.text
    assert '(link to "' not in bullet.text
    section = document.sections[0]
    assert section.left_margin.inches == 1
    assert document.core_properties.author == "Kyler Rasmussen"
    assert document.styles["Normal"].font.name is None
    _assert_theme_and_no_font_names(data)


W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_FONT_NAME_ATTRS = ("ascii", "hAnsi", "cs", "eastAsia")


def _assert_no_bold_brackets(document: Document) -> None:
    paragraphs = list(document.paragraphs)
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                paragraphs.extend(cell.paragraphs)
    for paragraph in paragraphs:
        for run in paragraph.runs:
            assert not (run.bold and "[" in (run.text or "")), run.text


def _assert_theme_and_no_font_names(data: bytes) -> None:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        theme = ET.fromstring(archive.read("word/theme/theme1.xml"))
        minor = next(theme.iter(A_NS + "minorFont"))
        latin = minor.find(A_NS + "latin")
        assert latin is not None and latin.get("typeface") == "Calibri"
        for name in ("word/document.xml", "word/styles.xml"):
            root = ET.fromstring(archive.read(name))
            for fonts in root.iter(W_NS + "rFonts"):
                for attr in _FONT_NAME_ATTRS:
                    assert fonts.get(W_NS + attr) in (None, ""), (name, fonts.attrib)
    _assert_no_bold_brackets(Document(BytesIO(data)))


def test_export_colours_locators_and_does_not_bold_brackets():
    markdown = """
# Interpreting Interpreter: Alma 63

## The Q&A

### What structure does he propose?

**[Not a lead]** (link to "Why does any"; page 2) and the rest of the answer stays plain.

## The Summary

After [briefly summarizing] (link to "Helaman, a son"; page 2) the chapter, he outlines the chiasm.

* **[A and A’]** (link to "Why does any"; page 2). The pair frames the chapter.
* [B and B’] (link to "Why does any"; page 2). A plain lead is red too.

As Squire concludes (link to "Why does any"; page 2):

> Alma 63 [could easily] (link to "Why does any"; page 2) have been written plain.

## Video Script

| # | Text | Image |
| --- | --- | --- |
| 1 | **[Not bold]** (link to "Why does any"; page 2) spoken aloud. | Title page |
"""
    data = markdown_to_docx(markdown)
    document = Document(BytesIO(data))
    joined = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "TITLE" not in joined
    assert "[Author]" not in joined
    assert "Question 1" not in joined
    _assert_no_bold_brackets(document)
    _assert_theme_and_no_font_names(data)

    woven = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith("After "))
    locator = next(run for run in woven.runs if "briefly summarizing" in run.text)
    assert locator.text.startswith("[briefly summarizing]")
    assert locator.text.endswith("page 2)")
    assert "\u201cHelaman, a son\u201d" in locator.text
    assert not locator.bold
    assert str(locator.font.color.rgb) == "FF0000"
    tail = woven.runs[-1]
    assert tail.text.startswith(" the chapter")
    assert not tail.bold
    assert tail.font.color.rgb is None

    answer = next(paragraph for paragraph in document.paragraphs if "rest of the answer" in paragraph.text)
    assert all(not run.bold for run in answer.runs)
    answer_locator = next(run for run in answer.runs if run.text.startswith("[Not a lead]"))
    assert str(answer_locator.font.color.rgb) == "FF0000"
    assert any(not run.bold and "rest of the answer" in run.text for run in answer.runs)

    lead = next(paragraph for paragraph in document.paragraphs if "[A and A’]" in paragraph.text)
    lead_run = next(run for run in lead.runs if run.text.startswith("[A and A’]"))
    assert not lead_run.bold
    assert str(lead_run.font.color.rgb) == "FF0000"
    assert any(not run.bold and "frames the chapter" in run.text for run in lead.runs)

    quote = next(paragraph for paragraph in document.paragraphs if "have been written plain" in paragraph.text)
    quote_locator = next(run for run in quote.runs if "[could easily]" in run.text)
    assert not quote_locator.bold
    assert str(quote_locator.font.color.rgb) == "FF0000"
    assert any(not run.bold and "have been written plain" in run.text for run in quote.runs)

    spoken = document.tables[0].rows[1].cells[1].paragraphs[0]
    assert all(not run.bold for run in spoken.runs)
    spoken_locator = next(run for run in spoken.runs if run.text.startswith("[Not bold]"))
    assert str(spoken_locator.font.color.rgb) == "FF0000"
    assert any("spoken aloud" in run.text and not run.bold for run in spoken.runs)


def _corpus_from_pages(pages: dict[int, str], *, used_printed: bool = True) -> PdfCorpus:
    return PdfCorpus(
        pages=[
            PdfPage(
                viewer_page=index,
                journal_page=journal,
                text=text,
                normalized=normalize_for_match(text),
            )
            for index, (journal, text) in enumerate(pages.items(), start=1)
        ],
        used_printed_pages=used_printed,
    )


def test_verify_locators_keeps_corrects_and_drops():
    corpus = _corpus_from_pages(
        {
            426: "The present article continues an earlier study of Nephite politics.",
            427: "The earliest Book of Mormon references to Lamanite politics are thin.",
            449: "The Book of Mormon does not provide a continuous narrative.",
        }
    )
    markdown = """
Hudson looks at [Lamanite politics] (link to "The present article"; page 426).
He also notes early glimpses (link to "The earliest Book"; page 1).
A fake claim appears (link to "No such paragraph exists here"; page 440).
As he concludes (link to “The Book of Mormon does not”; page 449):
"""
    report = verify_locators(markdown, corpus)
    assert report.kept == 2
    assert report.corrected == 1
    assert report.dropped == 1
    assert '(link to "The present article"; page 426)' in report.markdown
    assert '(link to "The earliest Book"; page 427)' in report.markdown
    assert "page 1" not in report.markdown
    assert "No such paragraph exists here" not in report.markdown
    assert "A fake claim appears." in report.markdown
    assert locator_count(report.markdown) == 3


def test_dropped_locator_spacing_keeps_a_dropped_initial():
    corpus = _corpus_from_pages({1: "The present article continues an earlier study."})
    markdown = (
        'A fake claim appears  (link to "No such paragraph exists here"; page 440). '
        "The next sentence stays.\n"
        "In this article, from . Robb Smith reads the opening.\n"
    )
    report = verify_locators(markdown, corpus)
    assert report.dropped == 1
    assert "A fake claim appears. The next sentence stays." in report.markdown
    assert "from . Robb Smith" in report.markdown
    assert "from. Robb" not in report.markdown


def test_verify_locators_corrects_a_label_woven_into_the_sentence():
    corpus = _corpus_from_pages(
        {
            70: "Helaman, a son of Alma, takes the records at the close of the war.",
        }
    )
    markdown = (
        'After [briefly summarizing] (link to "Helaman, a son"; page 99) '
        "the chapter, he outlines the chiasm."
    )
    report = verify_locators(markdown, corpus)
    assert report.corrected == 1
    assert report.dropped == 0
    assert 'After [briefly summarizing] (link to "Helaman, a son"; page 70) the chapter' in report.markdown
    assert "page 99" not in report.markdown


def test_verify_locators_keeps_bold_labels_and_corrects_their_pages():
    corpus = _corpus_from_pages(
        {
            2: "Three features of the surrounding clauses matter for the reading.",
        }
    )
    markdown = '**[The verb]** (link to "Three features"; page 9). The verb means confirm.'
    report = verify_locators(markdown, corpus)
    assert report.corrected == 1
    assert '**[The verb]** (link to "Three features"; page 2)' in report.markdown


def test_verify_locators_in_qa_section():
    corpus = _corpus_from_pages({4: "The Bible says nothing about his childhood."})
    markdown = """
## The Q&A

### What do the extra-biblical texts add?

They fill the silence (link to "The Bible says nothing"; page 1).
"""
    report = verify_locators(markdown, corpus)
    assert report.corrected == 1
    assert '(link to "The Bible says nothing"; page 4)' in report.markdown
    assert "What do the extra-biblical texts add?" in report.markdown


def test_verify_locators_does_not_guess_ambiguous_hits():
    corpus = _corpus_from_pages(
        {
            425: "The aftermath of the schism is narrated immediately.",
            440: "The aftermath of the massacre reshaped the coalition.",
            445: "The aftermath of Ammoron's death weakened the war effort.",
        }
    )
    markdown = 'Later (link to "The aftermath of"; page 99) the coalition broke.'
    report = verify_locators(markdown, corpus)
    assert report.dropped == 1
    assert report.corrected == 0
    assert "link to" not in report.markdown


def test_verify_locators_keeps_claimed_page_among_ambiguous_hits():
    corpus = _corpus_from_pages(
        {
            425: "The aftermath of the schism is narrated immediately.",
            440: "The aftermath of the massacre reshaped the coalition.",
        }
    )
    markdown = 'Later (link to "The aftermath of"; page 440) the coalition broke.'
    report = verify_locators(markdown, corpus)
    assert report.kept == 1
    assert '(link to "The aftermath of"; page 440)' in report.markdown


def test_verify_quotes_keeps_exact_and_ellipsis_spans():
    corpus = _corpus_from_pages(
        {
            449: (
                "A close reading of Mosiah through Helaman suggests that Lamanite "
                "history was shaped by more than inherited hostility toward the Nephites. "
                "The text instead reveals a dynamic society whose institutions evolved."
            ),
            450: (
                "The result is a more historically textured picture of the Lamanites, "
                "not merely a static foil to the Nephites."
            ),
        }
    )
    markdown = """
As Hudson concludes:

> A close reading of Mosiah through Helaman suggests that Lamanite history was shaped by more than inherited hostility toward the Nephites. ... The result is a more historically textured picture of the Lamanites, not merely a static foil to the Nephites.
"""
    report = verify_quotes(markdown, corpus)
    assert report.kept == 1
    assert report.corrected == 0
    assert report.dropped == 0
    assert "As Hudson concludes:" in report.markdown


def test_verify_quotes_repairs_paraphrase_using_pdf_wording():
    corpus = _corpus_from_pages(
        {
            3: (
                "As I conclude: although copper can be cargo, in this fragment it more "
                "plausibly memorializes a promise."
            )
        }
    )
    markdown = """
As Scholar concludes:

> although copper can be cargo, in this fragment it obviously memorializes a promise.
"""
    report = verify_quotes(markdown, corpus)
    assert report.corrected == 1
    assert "obviously" not in report.markdown
    assert "more plausibly memorializes a promise" in report.markdown
    assert report.markdown.strip().startswith("> ") or "> although copper can be cargo" in report.markdown


def test_verify_quotes_keeps_a_hyphenated_closing_quote():
    """The Squire PDF splits words across line breaks ('writ -\\nten') and a page header."""
    corpus = _corpus_from_pages(
        {
            83: (
                "Why does any of this matter? Alma 63 could easily have been "
                "writ -\n"
                "ten without all the bells and whistles of literary devices and "
                "sophisti -\n"
                "cated structural techniques. However, the incredible attention "
                "given to"
            ),
            84: (
                "84 • Interpreter 70 (2027)\n"
                "form and style, structure and content, is consistent with what is found "
                "throughout the book of Alma. A middle sentence that the quote will skip. "
                "Mormon appears to give particular care to crafting conclusions. "
                "Even mundane details are shared to match the project at hand —the writing of "
                "scrip -\n"
                "ture."
            ),
        }
    )
    markdown = """
As Squire concludes (link to "Why does any"; page 83):

> Why does any of this matter? Alma 63 could easily have been written without all the bells and whistles of literary devices and sophisticated structural techniques. However, the incredible attention given to form and style, structure and content, is consistent with what is found throughout the book of Alma. .... Mormon appears to give particular care to crafting conclusions. Even mundane details are shared to match the project at hand—the writing of scripture.
"""
    report = verify_quotes(markdown, corpus)
    assert report.kept == 1
    assert report.dropped == 0
    assert "As Squire concludes" in report.markdown
    assert "written without" in report.markdown
    assert "sophisticated" in report.markdown

    bad = """
As Squire concludes:

> Alma 63 could easily have been written by a later editor who invented the chiasm.
"""
    dropped = verify_quotes(bad, corpus)
    assert dropped.dropped == 1
    assert "later editor" not in dropped.markdown
    assert "As Squire concludes" not in dropped.markdown


def test_verify_quotes_drops_unverified_quote_and_attribution():
    corpus = _corpus_from_pages({1: "The warehouse fragment lists ten ingots of bright copper."})
    markdown = """
The fragment lists ingots.

As Scholar concludes:

> This sentence does not appear anywhere in the article at all.

The next paragraph follows.
"""
    report = verify_quotes(markdown, corpus)
    assert report.dropped == 1
    assert "This sentence does not appear" not in report.markdown
    assert "As Scholar concludes:" not in report.markdown
    assert "The fragment lists ingots." in report.markdown
    assert "The next paragraph follows." in report.markdown
