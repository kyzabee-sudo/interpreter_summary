# Spoken forms (voiceover only)

The narration text, captions and script table keep normal written forms. Only the audio gets spoken forms,
by adding entries to the article's `rep.json` (sent to xAI TTS as `replace`). The renderer counts the words of
each replacement to keep captions aligned, so a year mapped to "eighteen oh three" is 3 spoken words and an IPA
entry is 1.

- **Years:** say them the usual way. 1803 → "eighteen oh three", 1776 → "seventeen seventy-six",
  1830 → "eighteen thirty", 1842 → "eighteen forty-two", 2005 → "two thousand five".
- **Other numbers:** spell out page or verse numbers only if they are kept (lay-academic scripts have no page numbers);
  53 → "fifty-three". Scripture references like 6:6 → "six six" (add to `spoken_word_counts` if not in rep).
- **Ordinals:** 4th → "fourth", 19th century → "nineteenth century".
- **Numerals in names:** World War II → "World War Two", Joseph Smith Sr. → "Senior" (Jr. → "Junior").
- **Abbreviations:** St. → "Saint", ca./c. → "circa", e.g. → "for example", vs. → "versus".
- **URLs:** interpreterfoundation.org → "interpreter foundation dot org" (tts_xai.py does this automatically).
- **Names:** use `lds_bible.json` (Church pronunciation guide readings for Book of Mormon names; standard English
  readings for Bible names). Add the article's author and any unusual names to the article `rep.json`.
  Flag any name you are unsure of to Kyler for a listen check.
- Avoid symbols such as &, / and parentheses in narration; break up very long sentences.
