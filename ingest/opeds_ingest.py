"""Ingest Takshashila's op-eds so they are retrievable, without scraping partner outlets.

Takshashila writes regularly for the opinion pages of major publications (The Hindu, Mint,
Indian Express, The Diplomat, NDTV, Moneycontrol …). Those articles live on the partner
mastheads, not on takshashila.org.in, so the site crawler — which stays on-host and records
off-site links only as references — never ingests them. The result Pranay flagged: the
system could not correlate or retrieve op-eds.

The fix reads the institution's *own* News page, which lists every op-ed with its title,
author(s), date and outlet, each linking out to the publication. We materialise one
knowledge-base document per op-ed from that listing alone — the title, byline, outlet, date
and the external URL. No partner article body is fetched, so this is well within terms of
service, and each op-ed becomes searchable by topic, person, outlet, theme and date.

The document is stored with ``source_type = 'website'`` so it flows through the existing
chunking, embedding, retrieval, dashboard and planner paths unchanged, and is tagged
``content_type = 'OpEd'`` in its metadata (and department 'OpEd') so it can be filtered.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from config.settings import settings
from database import db
from utils.dates import now_local, parse_datetime
from utils.logging_utils import get_logger
from utils.text import content_hash, dedupe_preserve_order, sanitise_text, summarise, weighted_themes

log = get_logger(__name__)

# "Jul 30, 2026" or "Jan 3, 2026" at the start of the byline line.
_DATE_RE = re.compile(r"([A-Z][a-z]{2,8}\.?\s+\d{1,2},\s+\d{4})")
# Outlets seen on the listing; used only to split the trailing outlet from the author list.
# This is a convenience for display/faceting — the full byline is always preserved verbatim.
KNOWN_OUTLETS = [
    "The Hindu", "Hindustan Times", "Indian Express", "The Indian Express", "Mint",
    "Moneycontrol", "Money Control", "MoneyControl", "Deccan Herald", "The Deccan Herald",
    "Times of India", "The Times of India", "The Times Of India", "NDTV", "The Print",
    "ThePrint", "The Diplomat", "The National Interest", "Nikkei Asia", "East Asia Forum",
    "ThinkChina", "India's World", "India\u2019s World", "War on the Rocks", "War On the Rocks",
    "Firstpost", "FirstPost", "Frontline", "The Frontline", "Outlook", "Outlook Business",
    "The New Indian Express", "News18", "News 18", "The Economic Times", "The Wire China",
    "StratNews Global", "Strat News Global", "StratNewsGlobal", "Stratnewsglobal",
    "South Asian Voices", "Scroll", "Medianama", "Mero Tribune", "X (Twitter)",
    "Life of Soldiers Magazine", "The Gist/StratNewsGlobal", "ASPI The Strategist",
    "Nikkei Asia", "The New York Times", "BBC", "Reuters", "Bloomberg",
]


def _norm_href(href: str) -> str:
    """Clean a listing href. Some entries wrap the URL in parentheses or add a trailing
    ' - Tag'; keep the URL itself intact and strip the obvious noise."""
    href = (href or "").strip()
    # A few listing rows read like "https://(www.ndtv.com/...)" or end with " - Geostrategy".
    href = href.strip("()")
    href = re.sub(r"\s+-\s+[A-Za-z ]+$", "", href).strip()
    if href.startswith("(") and href.endswith(")"):
        href = href[1:-1]
    return href


def _split_byline(meta_text: str) -> Dict[str, Optional[str]]:
    """From "Jul 30, 2026 Amit Kumar The Hindu" derive date, authors and outlet.

    The date is unambiguous; the outlet is matched against the known-outlet suffixes so the
    remainder is the author list. If the outlet is unknown the whole remainder is kept as the
    byline and the outlet is left blank — nothing is guessed.
    """
    text = sanitise_text(meta_text)
    date_str = None
    match = _DATE_RE.search(text)
    if match:
        date_str = match.group(1)
        text = (text[: match.start()] + " " + text[match.end():]).strip()
    remainder = text.strip(" -\u2013")
    outlet = None
    for candidate in sorted(KNOWN_OUTLETS, key=len, reverse=True):
        if remainder.endswith(candidate):
            outlet = candidate
            remainder = remainder[: -len(candidate)].strip(" ,;-")
            break
    authors = remainder.strip(" ,;-") or None
    return {"date": date_str, "authors": authors, "outlet": outlet, "byline": text.strip()}


def parse_opeds_html(html: str, base_url: str = "") -> List[Dict[str, Any]]:
    """Parse the News/op-ed listing page into structured op-ed records.

    Each op-ed on the page is a heading whose link points to the partner publication,
    followed by a byline line ("date author(s) outlet") linking to the same URL. We group
    anchors by their destination URL: the one inside a heading gives the title, the other
    gives the byline. This is resilient to the exact tag names Quarto emits.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    # Group anchors by normalised destination; collect heading-anchors and byline-anchors.
    by_url: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for anchor in soup.find_all("a", href=True):
        href = _norm_href(anchor["href"])
        if not href.lower().startswith("http"):
            continue
        # Skip on-site navigation and social/share links.
        low = href.lower()
        if "takshashila.org.in" in low:
            continue
        text = sanitise_text(anchor.get_text(" ", strip=True))
        if not text:
            continue
        in_heading = anchor.find_parent(["h1", "h2", "h3", "h4", "h5", "h6"]) is not None
        looks_like_byline = bool(_DATE_RE.search(text))
        record = by_url.setdefault(href, {"url": href, "title": None, "meta": None})
        if href not in order:
            order.append(href)
        if in_heading and not looks_like_byline:
            # Prefer the longest heading text as the title (avoids stray short anchors).
            if not record["title"] or len(text) > len(record["title"]):
                record["title"] = text
        elif looks_like_byline:
            record["meta"] = text
        elif not record["title"]:
            record["title"] = text

    opeds: List[Dict[str, Any]] = []
    for href in order:
        record = by_url[href]
        title = record.get("title")
        if not title:
            continue
        byline = _split_byline(record.get("meta") or "")
        opeds.append(
            {
                "title": title,
                "url": href,
                "date": byline["date"],
                "authors": byline["authors"],
                "outlet": byline["outlet"],
                "byline": byline["byline"],
            }
        )
    return opeds


def _oped_uuid(url: str) -> str:
    return "oped::" + hashlib.blake2b(url.strip().lower().encode("utf-8"), digest_size=10).hexdigest()


def _store_oped(record: Dict[str, Any]) -> bool:
    """Materialise one op-ed as a knowledge-base document. Returns True if written/updated."""
    title = sanitise_text(record.get("title") or "")
    url = (record.get("url") or "").strip()
    if not title or not url:
        return False

    outlet = record.get("outlet")
    authors = record.get("authors")
    date_str = record.get("date")
    published = parse_datetime(date_str) if date_str else None

    # The document body is the op-ed's own metadata — enough for semantic retrieval by
    # topic, person and outlet — never the partner's article text.
    body_bits = [title]
    if authors and outlet:
        body_bits.append(f"An op-ed by {authors}, published in {outlet}.")
    elif outlet:
        body_bits.append(f"An op-ed published in {outlet}.")
    elif authors:
        body_bits.append(f"An op-ed by {authors}.")
    if date_str:
        body_bits.append(f"Published on {date_str}.")
    body = " ".join(body_bits)

    themes = weighted_themes(title, "")
    digest = content_hash(f"{title}|{authors}|{outlet}|{date_str}")

    uuid = _oped_uuid(url)
    existing = db.query_one("SELECT content_hash FROM documents WHERE uuid = ?", (uuid,))
    if existing is not None and existing["content_hash"] == digest:
        return False  # unchanged; incremental

    metadata = {
        "content_type": "OpEd",
        "outlet": outlet,
        "authors": authors,
        "byline": record.get("byline"),
        "published_date": date_str,
        "external_url": url,
        "source_platform": "oped",
        "organization": "The Takshashila Institution",
    }
    document = {
        "uuid": uuid,
        "source_type": "website",
        "source_id": uuid,
        "url": url,
        "title": title,
        "summary": summarise(body) or body[:400],
        "body": body,
        "author": authors,
        "programme": None,
        "department": "OpEd",
        "themes": db.dumps(themes),
        "keywords": db.dumps(dedupe_preserve_order([*(themes or []), *( [outlet] if outlet else [])])),
        "entities": db.dumps({"outlet": outlet, "authors": authors}),
        "created_at": published.isoformat() if published else None,
        "modified_at": published.isoformat() if published else None,
        "ingested_at": now_local().isoformat(),
        "content_hash": digest,
        "metadata": db.dumps(metadata),
    }
    db.upsert("documents", document, conflict_key="uuid")
    return True


def ingest_opeds(urls: Optional[List[str]] = None, html: Optional[str] = None) -> Dict[str, Any]:
    """Fetch and ingest Takshashila's op-ed listing(s) as retrievable documents.

    ``urls`` defaults to settings.opeds_index_urls. ``html`` may be supplied directly (used
    by tests and for offline ingestion of a saved page); when given, ``urls`` is ignored.
    Failures on any one page are logged and skipped so a single unreachable page never
    breaks the run.
    """
    db.init_db()
    result: Dict[str, Any] = {"pages": 0, "found": 0, "stored": 0, "unchanged": 0, "errors": []}

    pages: List[tuple[str, str]] = []
    if html is not None:
        pages.append(("(provided)", html))
    else:
        targets = urls if urls is not None else settings.opeds_index_urls
        for url in targets:
            try:
                import requests

                response = requests.get(
                    url,
                    headers={"User-Agent": settings.crawl_user_agent},
                    timeout=settings.crawl_timeout,
                )
                response.raise_for_status()
                pages.append((url, response.text))
            except Exception as exc:  # a broken page must not stop the others
                log.warning("op-ed listing %s failed: %s", url, exc)
                result["errors"].append({"url": url, "error": str(exc)[:200]})

    for url, page_html in pages:
        result["pages"] += 1
        try:
            records = parse_opeds_html(page_html, base_url=url)
        except Exception as exc:
            log.warning("could not parse op-ed listing %s: %s", url, exc)
            result["errors"].append({"url": url, "error": str(exc)[:200]})
            continue
        result["found"] += len(records)
        for record in records:
            if _store_oped(record):
                result["stored"] += 1
            else:
                result["unchanged"] += 1

    db.set_state("last_opeds_ingest", now_local().isoformat())
    db.record_job("opeds_ingest", "success", db.dumps({k: v for k, v in result.items() if k != "errors"}))
    result["documents"] = int(
        db.scalar("SELECT COUNT(*) FROM documents WHERE department = 'OpEd'") or 0
    )
    return result


if __name__ == "__main__":  # pragma: no cover
    print(ingest_opeds())
