# ChatGPT workflow (no on-camera script)

Kyler's Grok bot keeps the default: the main post includes the on-camera `## Video Script` table (about 10 rows, first person, ending `and I'll see you next time.`).

When ChatGPT runs this workflow, that table is not needed. The voiceover reel uses the Video Script (formerly called the Lay Academic script). Opt in so the draft does not write the on-camera table and the checkers do not require it.

## Turn the on-camera table off

Any one of these. The default, with the flag absent, still writes the table.

```bash
interpreter-summary summarize article.pdf -o summary.md --docx summary.docx --no-video-script
```

```python
await summarize_pdf(pdf_bytes, filename, settings, include_video_script=False)
```

On the web form, check **Omit the on-camera Video Script table**. It is unchecked unless you check it.

In that mode the model is told not to write the on-camera table or its sign-off. The checks `script-table`, `script-rows`, `script-cells`, and `script-signoff`, and the video length line, are skipped. A table the model writes anyway is removed from the saved post. The Title, Takeaway, Q&A, and Summary are still written. The Video Script is still written as `<article> - Video Script.docx`.

## Feed the Video Script narration to the renderer

The reel renderer is [renderer-mcp](../renderer-mcp/README.md). Do not call `render_package` first. Stage the package, wait for a person to approve the script and the pictures, then start the render. `parse_lay_script` maps the Video Script table onto the package fields below. Do not build those rows from the on-camera table (columns #, Text, Image); this mode does not produce one.

Every row except the last needs its own picture. The article title page, abstract, or first page is for the last (outro) row only.

1. Call `parse_lay_script` with the full Video Script (title, script table, Post Caption, Image Sources); older scripts titled "Lay Academic Script" are still accepted. It returns one package row per table row, plus warnings. An image cue is not a picture yet.
2. Find a real image for every row. Call `search_images` for Wikimedia Commons, or use files the person attaches (Joseph Smith Papers, Church History Library). Put each `https://` URL or `file:<name>` in `rows[].image`, and put the credit lines in `credits`.
3. Call `stage_package`. It validates the package, including picture variety, and returns `script_for_approval_markdown` plus a picture sheet. It does not voice or render anything.
4. Show that table and the picture sheet and wait for approval. If the script or the pictures change, call `stage_package` again.
5. Only after approval, call `start_render` with that `job_id` and `script_approved=true`. Then call `render_job_status` every 30–60 seconds until the job is done.
6. Call `review_render(job_id)`. Report failed checks and listen-through differences, and give the download link.

`render_package` is still a one-step call. It refuses unless `script_approved=true`, and that flag is only for a script the person has already approved.

| Video Script column | `render_package` field |
| --- | --- |
| Narration (spoken) | `rows[].narration` (what the voice says) |
| On-screen caption | `rows[].caption` when the written spelling differs from the narration. Drop the ` / ` and ` // ` card markers; the renderer chunks captions itself. `parse_lay_script` does this. |
| Image | `rows[].image` as an `https://` URL or an attached file (`file:<name>`), not the short cue text alone. `parse_lay_script` keeps the cue in `image_cue` until a real picture replaces it. |
| Post Caption | `post_caption` |
| Script title, without the `: Video Script` suffix (or the older `: Lay Academic Script`) | `title` (70 characters or fewer) |

Image credits from the script's Image Sources section go in `credits`. Keep image identifications and caveats (e.g. “context image, not the quoted manuscript”) in the script’s Image Notes column or Image Sources section. Copy the applicable note to `rows[].image_note` or `rows[].extra_shots[].image_note` so it appears in the approval script for the video description. Do not burn these notes into the artwork, captions, or quote cards. Keep source and licence credits on the end card as before. A phonetic spelling that the narration column gives for a name can go in `pronunciations` (`{"Name": "respelling"}`); captions keep the normal spelling. The last Video Script row already points viewers at interpreterfoundation.org, which is also the renderer's default `end_card_url`.

The tool schema and limits are in [renderer-mcp/DEPLOY.md](../renderer-mcp/DEPLOY.md) (Step 3).
