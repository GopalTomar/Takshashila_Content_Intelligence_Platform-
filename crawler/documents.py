"""Downloadable document handling: PDFs, reports, briefs and course material."""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Dict, Optional

from config.settings import settings
from utils.logging_utils import get_logger
from utils.text import (
    content_hash,
    extract_organisations,
    keywords,
    normalise_whitespace,
    reading_time_minutes,
    summarise,
    weighted_themes,
    word_count,
)

log = get_logger(__name__)


def extract_pdf_text(content: bytes) -> str:
    """Extract text from a PDF. Returns an empty string for scanned documents."""
    try:
        from pypdf import PdfReader
    except ImportError:
        try:
            from PyPDF2 import PdfReader  # type: ignore
        except ImportError:
            log.warning("pypdf is not installed; PDF text extraction is disabled")
            return ""
    try:
        reader = PdfReader(io.BytesIO(content))
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text() or "")
            except Exception as exc:
                log.debug("Page extraction failed: %s", exc)
        return normalise_whitespace("\n\n".join(pages))
    except Exception as exc:
        log.warning("PDF parsing failed: %s", exc)
        return ""


def pdf_metadata(content: bytes) -> Dict[str, Any]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return {}
    try:
        reader = PdfReader(io.BytesIO(content))
        info = reader.metadata or {}
        return {
            "pdf_title": str(info.get("/Title") or "").strip() or None,
            "pdf_author": str(info.get("/Author") or "").strip() or None,
            "pdf_subject": str(info.get("/Subject") or "").strip() or None,
            "pdf_pages": len(reader.pages),
        }
    except Exception:
        return {}


def save_document(content: bytes, url: str, directory: Optional[Path] = None) -> Path:
    """Persist the original file so provenance survives a re-crawl."""
    target = Path(directory or settings.doc_dir)
    target.mkdir(parents=True, exist_ok=True)
    name = url.rstrip("/").split("/")[-1] or "document.pdf"
    safe = "".join(char for char in name if char.isalnum() or char in "._-")[:120] or "document.pdf"
    path = target / f"{content_hash(url)[:10]}_{safe}"
    path.write_bytes(content)
    return path


def build_pdf_record(content: bytes, url: str, referrer: Optional[str] = None) -> Dict[str, Any]:
    """Turn a downloaded PDF into the same shape as a crawled page."""
    text = extract_pdf_text(content)
    meta = pdf_metadata(content)
    stored = save_document(content, url)
    title = meta.get("pdf_title") or url.rstrip("/").split("/")[-1]
    return {
        "url": url,
        "canonical_url": url,
        "doc_type": "pdf",
        "title": normalise_whitespace(title),
        "meta_description": meta.get("pdf_subject"),
        "author": meta.get("pdf_author"),
        "body": text,
        "summary": summarise(text),
        "keywords": keywords(text, top_n=18),
        "themes": weighted_themes(title, text),
        "entities": {"organisations": extract_organisations(text)},
        "word_count": word_count(text),
        "reading_minutes": reading_time_minutes(text),
        "content_hash": content_hash(text or url),
        "pages": meta.get("pdf_pages"),
        "stored_path": str(stored),
        "referrer": referrer,
        "extraction_ok": bool(text.strip()),
    }
