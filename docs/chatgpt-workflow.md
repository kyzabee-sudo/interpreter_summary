# ChatGPT workflow (no on-camera script)

Kyler's Grok bot keeps the default: the main post includes the on-camera `## Video Script` table (about 10 rows, first person, ending `and I'll see you next time.`).

When ChatGPT runs this workflow, that table is not needed. The voiceover reel uses the Lay Academic script. Opt in so the draft does not write the on-camera table and the checkers do not require it.

## Turn the on-camera table off

Any one of these. The default, with the flag absent, still writes the table.

```bash
interpreter-summary summarize article.pdf -o summary.md --docx summary.docx --no-video-script
```

```python
await summarize_pdf(pdf_bytes, filename, settings, include_video_script=False)
```

On the web form, check **Omit the on-camera Video Script table**. It is unchecked unless you check it.

In that mode the model is told not to write the on-camera table or its sign-off. The checks `script-table`, `script-rows`, `script-cells`, and `script-signoff`, and the video length line, are skipped. A table the model writes anyway is removed from the saved post. The Title, Takeaway, Q&A, and Summary are still written. The Lay Academic script is still written as `<article> - Lay Academic Script.docx`.

## Feed the Lay Academic narration to the renderer

The reel renderer is [renderer-mcp](../renderer-mcp/README.md). Call `render_package` with one row per Lay Academic table row. Do not build those rows from an on-camera Video Script; this mode does not produce one.

| Lay Academic column | `render_package` field |
| --- | --- |
| Narration (spoken) | `rows[].narration` (what the voice says) |
| On-screen caption | `rows[].caption` when the written spelling differs from the narration. Drop the ` / ` and ` // ` card markers; the renderer chunks captions itself. |
| Image | `rows[].image` as an `https://` URL or an attached file (`file:<name>`), not the short cue text alone |
| Post Caption | `post_caption` |
| Script title, without the `: Lay Academic Script` suffix | `title` (70 characters or fewer) |

Image credits from the script's Image Sources section go in `credits`. A phonetic spelling that the narration column gives for a name can go in `pronunciations` (`{"Name": "respelling"}`); captions keep the normal spelling. The last Lay Academic row already points viewers at interpreterfoundation.org, which is also the renderer's default `end_card_url`.

Then call `render_job_status` until the job is done. The tool schema and limits are in [renderer-mcp/DEPLOY.md](../renderer-mcp/DEPLOY.md).
