"""Bounded extraction of one native ChatGPT article PDF before any Gemini call.

The original PDF is not sent to Google; the same page-keyed text contract used
by draft_script is built from the complete PDF, with no silent page omission.
"""
from __future__ import annotations

import os
import re
import selectors
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from pydantic import ValidationError

from . import drafting as D
from .config import Config
from .package import Fetcher, FileRef

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_TEXT_BYTES = D.MAX_SOURCE_CHARS * 4 + D.MAX_SOURCE_PAGES * 20


def _download(cfg: Config, file: FileRef) -> bytes:
    """Follow only the existing public HTTPS file-fetch guard; never log URLs."""
    deadline = time.monotonic() + 25
    guard = Fetcher(cfg, [], cfg.fixture_dir, time.time() + 25)
    url = file.download_url
    try:
        for _ in range(4):
            parsed = urlparse(url)
            if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None:
                raise D.DraftError("The native PDF attachment must have a safe HTTPS download URL; no Gemini request was made.")
            guard._check_host(url)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # requests doesn't log signed URL strings at INFO like httpx does.
            # The native file reference is the only accepted source; no cookies
            # or credentials are passed to redirects.
            with requests.get(url, stream=True, timeout=(min(8, remaining), min(8, remaining)),
                              allow_redirects=False, auth=lambda req: req) as response:
                if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                    url = urljoin(url, response.headers["location"])
                    continue
                if response.status_code != 200:
                    raise D.DraftError("Could not download the attached PDF. No Gemini request was made.")
                size = int(response.headers.get("content-length") or 0)
                if size > MAX_PDF_BYTES:
                    raise D.DraftError("The PDF exceeds the 50 MiB attachment limit; no Gemini request was made.")
                data = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    data.extend(chunk)
                    if len(data) > MAX_PDF_BYTES:
                        raise D.DraftError("The PDF exceeds the 50 MiB attachment limit; no Gemini request was made.")
                    if time.monotonic() > deadline:
                        raise D.DraftError("PDF download timed out; no Gemini request was made.")
                return bytes(data)
    except D.DraftError:
        raise
    except Exception:
        # Do not include addresses, signed download links, server messages or
        # potentially private PDF metadata in tool errors.
        raise D.DraftError("Could not safely fetch the attached PDF. No Gemini request was made.") from None
    raise D.DraftError("PDF download did not finish; no Gemini request was made.")


def _bounded_command(args: list[str], limit: int, timeout: float) -> bytes:
    """Bound stdout and time for the Linux Poppler child; never return stderr."""
    deadline = time.monotonic() + timeout
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        raise D.DraftError("PDF extraction is not available; provide printed-page text. No Gemini request was made.") from None
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            out = bytearray()
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not sel.select(left):
                    raise D.DraftError("PDF extraction exceeded its processing time; no Gemini request was made.")
                data = os.read(proc.stdout.fileno(), 64 * 1024)
                if not data:
                    break
                out.extend(data)
                if len(out) > limit:
                    raise D.DraftError("PDF extracted text exceeds the bounded input size; no Gemini request was made.")
            if proc.wait(timeout=max(.1, deadline - time.monotonic())) != 0:
                raise D.DraftError("The PDF could not be read. No Gemini request was made.")
            return bytes(out)
    except subprocess.TimeoutExpired:
        raise D.DraftError("PDF extraction timed out; no Gemini request was made.") from None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def extract_pdf(data: bytes, request: D.PdfDraftInput) -> D.DraftInput:
    if not request.source_approved:
        raise D.DraftError("Ask for approval to send the extracted article text and optional voice sample to Google for one paid draft.")
    if len(data) > MAX_PDF_BYTES or b"%PDF-" not in data[:1024]:
        raise D.DraftError("Attach one readable PDF no larger than 50 MiB. No Gemini request was made.")
    with tempfile.TemporaryDirectory(prefix="interpreter-draft-") as tmp:
        pdf = Path(tmp) / "article.pdf"
        pdf.write_bytes(data)
        info = _bounded_command(["pdfinfo", str(pdf)], 64 * 1024, 8).decode("utf-8", errors="replace")
        match = re.search(r"(?m)^Pages:\s*(\d+)\s*$", info)
        if not match:
            raise D.DraftError("Could not determine the PDF page count; no Gemini request was made.")
        count = int(match.group(1))
        expected = request.last_printed_page - request.first_printed_page + 1
        if not 1 <= count <= D.MAX_SOURCE_PAGES or count != expected:
            raise D.DraftError(f"PDF has {count} pages; the supplied consecutive printed range has {expected}. Check the actual article pagination (maximum {D.MAX_SOURCE_PAGES} pages). No Gemini request was made.")
        # Keep page breaks, headers, footnotes, and original text. No summary or
        # truncation, no automatic OCR, no guessed printed page numbers.
        raw = _bounded_command(["pdftotext", "-enc", "UTF-8", "-layout", str(pdf), "-"], MAX_TEXT_BYTES, 30)
        try:
            pages = raw.decode("utf-8").split("\f")
        except UnicodeError:
            raise D.DraftError("PDF text encoding could not be verified; no Gemini request was made.") from None
        if pages and not pages[-1].strip():
            pages.pop()
        if len(pages) != count:
            raise D.DraftError("PDF page boundaries could not be verified; no Gemini request was made.")
        text_pages = []
        for index, page in enumerate(pages):
            label = request.first_printed_page + index
            if not page.strip():
                raise D.DraftError(f"Printed page {label} has no extractable text. Supply verified OCR/page text; no Gemini request was made.")
            # Recognize only the journal's explicit running-header pattern;
            # otherwise retain the editor-verified consecutive offset. Never
            # guess an offset from dates, verse numbers or footnotes.
            headers = [line.strip() for line in page.splitlines() if line.strip()][:3]
            recognized = []
            for line in headers:
                left = re.match(r"^(\d{1,4})\s*[•·]\s*Interpreter\b", line)
                right = re.match(r"^.{1,120},\s*[“\"].{1,120}[”\"]\s*[•·]\s*(\d{1,4})$", line)
                header = left or right
                if header:
                    recognized.append(line)
                    if int(header.group(1)) != label:
                        raise D.DraftError(f"Printed journal header conflicts with the supplied range at PDF page {index + 1}; verify the printed pagination. No Gemini request was made.")
            body = " ".join(line.strip() for line in page.splitlines() if line.strip() not in recognized)
            if len(re.sub(r"[^\w]", "", body)) < 20:
                raise D.DraftError(f"Printed page {label} has too little extractable text to verify completeness. Supply checked OCR/page text; no Gemini request was made.")
            text_pages.append({"page": label, "text": page.strip()})
        try:
            return D.DraftInput.model_validate({**request.model_dump(exclude={"first_printed_page", "last_printed_page"}),
                                                "source_pages": text_pages})
        except ValidationError:
            raise D.DraftError(f"PDF text exceeds a drafting limit ({D.MAX_SOURCE_PAGE_CHARS:,} characters per page or {D.MAX_SOURCE_CHARS:,} total); no text was truncated and no Gemini request was made.") from None


def prepare_pdf(cfg: Config, request: D.PdfDraftInput, files: list[FileRef] | None) -> D.DraftInput:
    if not request.source_approved:
        raise D.DraftError("Ask for approval to send the extracted article text and optional voice sample to Google for one paid draft.")
    if not files or len(files) != 1:
        raise D.DraftError("Attach exactly one original article PDF. No Gemini request was made.")
    return extract_pdf(_download(cfg, files[0]), request)
