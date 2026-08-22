"""Current-news ingestion from RSS feeds and, when configured, NewsAPI.

Only publicly published feeds are read, and only the summary each publisher chooses to
syndicate is stored. Full article bodies are not scraped from behind paywalls.
"""
from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from config.settings import settings
from database import db
from utils.dates import now_local, parse_datetime
from utils.logging_utils import get_logger
from utils.text import (
    clean_html,
    content_hash,
    extract_organisations,
    keywords,
    normalise_whitespace,
    summarise,
    weighted_themes,
)

log = get_logger(__name__)

ITEM_RE = re.compile(r"<item\b.*?</item>|<entry\b.*?</entry>", re.DOTALL | re.IGNORECASE)
TAG_VALUE_RE = {
    "title": re.compile(r"<title[^>]*>(.*?)</title>", re.DOTALL | re.IGNORECASE),
    "link": re.compile(r"<link[^>]*?href=\"([^\"]+)\"|<link[^>]*>(.*?)</link>", re.DOTALL | re.IGNORECASE),
    "description": re.compile(r"<(?:description|summary|content)[^>]*>(.*?)</(?:description|summary|content)>", re.DOTALL | re.IGNORECASE),
    "date": re.compile(r"<(?:pubDate|published|updated|dc:date)[^>]*>(.*?)</(?:pubDate|published|updated|dc:date)>", re.DOTALL | re.IGNORECASE),
}
CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.DOTALL)


def _clean_field(value: Optional[str]) -> str:
    if not value:
        return ""
    match = CDATA_RE.search(value)
    if match:
        value = match.group(1)
    return clean_html(value)


def parse_feed(xml: str) -> List[Dict[str, str]]:
    """Parse RSS or Atom without requiring feedparser (used if it is unavailable)."""
    items: List[Dict[str, str]] = []
    for block in ITEM_RE.findall(xml or ""):
        title = _clean_field(_first(TAG_VALUE_RE["title"].search(block)))
        link_match = TAG_VALUE_RE["link"].search(block)
        link = ""
        if link_match:
            link = (link_match.group(1) or link_match.group(2) or "").strip()
        description = _clean_field(_first(TAG_VALUE_RE["description"].search(block)))
        published = _clean_field(_first(TAG_VALUE_RE["date"].search(block)))
        if title and link:
            items.append({"title": title, "link": link, "summary": description, "published": published})
    return items


def _first(match) -> Optional[str]:
    if not match:
        return None
    for group in match.groups():
        if group:
            return group
    return None


def fetch_feed(url: str, limit: Optional[int] = None) -> List[Dict[str, str]]:
    import requests

    browser_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
    response = None
    for user_agent in (settings.crawl_user_agent, browser_ua):
        try:
            response = requests.get(
                url,
                timeout=settings.crawl_timeout,
                headers={"User-Agent": user_agent, "Accept": "application/rss+xml, application/xml, text/xml, */*"},
            )
            response.raise_for_status()
            break
        except Exception as exc:
            last_error = exc
            response = None
    if response is None:
        log.warning("News feed unavailable (%s): %s", url, last_error)
        return []

    try:
        import feedparser

        parsed = feedparser.parse(response.content)
        items = [
            {
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "summary": clean_html(entry.get("summary", "") or entry.get("description", "")),
                "published": entry.get("published", "") or entry.get("updated", ""),
            }
            for entry in parsed.entries
        ]
    except ImportError:
        items = parse_feed(response.text)

    return items[: limit or settings.news_max_per_feed]


def fetch_newsapi(query: str = "India policy", page_size: int = 50) -> List[Dict[str, str]]:
    """Fetch from NewsAPI when NEWS_API_KEY is configured."""
    if not settings.news_api_key:
        return []
    import requests

    try:
        response = requests.get(
            "https://newsapi.org/v2/everything",
            params={
                "q": query,
                "language": "en",
                "sortBy": "publishedAt",
                "pageSize": min(100, page_size),
                "from": (now_local() - timedelta(days=settings.news_lookback_days)).date().isoformat(),
            },
            headers={"X-Api-Key": settings.news_api_key},
            timeout=settings.crawl_timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        log.warning("NewsAPI request failed: %s", exc)
        return []

    return [
        {
            "title": article.get("title") or "",
            "link": article.get("url") or "",
            "summary": clean_html(article.get("description") or ""),
            "published": article.get("publishedAt") or "",
            "source": (article.get("source") or {}).get("name"),
        }
        for article in payload.get("articles", [])
    ]


def store_article(item: Dict[str, str], source: Optional[str] = None) -> bool:
    """Store one article, whatever source produced it. Returns True when it is new.

    This is the single storage step for every connector. It runs the same normalisation,
    theme detection, entity extraction, keyword extraction and hashing regardless of origin,
    so a think-tank article, a research paper and an RSS item are treated identically.
    """
    url = (item.get("link") or item.get("url") or "").strip()
    headline = normalise_whitespace(item.get("title") or "")
    if not url or not headline:
        return False

    article_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    if db.query_one("SELECT id FROM news_articles WHERE id = ? OR url = ?", (article_id, url)):
        return False

    published = parse_datetime(item.get("published"))
    # A connector may supply a fuller body than the syndicated summary; prefer it.
    body = normalise_whitespace(item.get("body") or item.get("summary") or "")
    blob = f"{headline}\n{body}"
    tags = item.get("tags") or []
    db.upsert(
        "news_articles",
        {
            "id": article_id,
            "url": url,
            "headline": headline,
            "summary": summarise(body) or body[:400],
            "body": body,
            "source": source or item.get("source") or urlparse(url).netloc.replace("www.", ""),
            "source_type": item.get("source_type") or "news",
            "trust_tier": item.get("trust_tier") or _infer_trust_tier(url),
            "author": normalise_whitespace(item.get("author") or "") or None,
            "language": item.get("language") or "en",
            "tags": db.dumps(tags if isinstance(tags, list) else []),
            "country": "IN" if any(token in url for token in (".in/", ".in?", "indianexpress", "thehindu", "pib.gov")) else None,
            "published_at": published.isoformat() if published else now_local().isoformat(),
            "fetched_at": now_local().isoformat(),
            "themes": db.dumps(weighted_themes(headline, body)),
            "entities": db.dumps({"organisations": extract_organisations(blob)}),
            "keywords": db.dumps(keywords(blob, top_n=12)),
            "content_hash": content_hash(blob),
        },
        conflict_key="id",
    )
    return True


def _infer_trust_tier(url: str) -> str:
    """Fall back to a trust tier from the URL when a connector did not set one."""
    from news.correlate import _source_tier

    return _source_tier({"url": url})["tier"]


def refresh_news(
    feeds: Optional[List[str]] = None,
    include_newsapi: bool = True,
    use_connectors: bool = True,
) -> Dict[str, Any]:
    """Discover from every configured source and store new items.

    Backward compatible: passing `feeds=[...]` still ingests exactly those RSS URLs and
    nothing else, as before. With no `feeds` argument, the multi-source connector framework
    runs — RSS, arXiv, GitHub releases, REST, NewsAPI, HTML — each in isolation, so one
    failing source never stops the rest. Every item, whatever its origin, passes through the
    same `store_article` pipeline.
    """
    db.init_db()
    started = now_local().isoformat()

    # Legacy path: an explicit feed list means "just these RSS feeds", unchanged.
    if feeds is not None:
        added, seen = 0, 0
        for feed_url in feeds:
            items = fetch_feed(feed_url)
            seen += len(items)
            label = urlparse(feed_url).netloc.replace("www.", "")
            for item in items:
                if store_article(item, source=label):
                    added += 1
        if include_newsapi and settings.news_api_key:
            for item in fetch_newsapi():
                seen += 1
                if store_article(item):
                    added += 1
        prune_old_articles()
        db.set_state("last_news_refresh", now_local().isoformat())
        db.record_job("news_refresh", "success", f"{added} new of {seen} seen", started_at=started)
        return {"seen": seen, "added": added, "feeds": len(feeds), "at": now_local().isoformat()}

    if not use_connectors:
        return refresh_news(feeds=list(settings.news_rss_feeds), include_newsapi=include_newsapi)

    # Multi-source path.
    from news.sources import build_connectors

    connectors = build_connectors()
    added, seen, duplicates = 0, 0, 0
    per_source: Dict[str, int] = {}
    failures: List[str] = []
    seen_hashes: set = set()

    for connector in connectors:
        items = connector.run()  # never raises; logs and returns [] on failure
        if not items and not connector.spec.enabled:
            continue
        source_added = 0
        for source_item in items:
            seen += 1
            payload = source_item.to_item()
            # In-run dedup across sources: the same story often appears in several feeds.
            digest = content_hash(f"{normalise_whitespace(payload['title'])}")
            if digest in seen_hashes:
                duplicates += 1
                continue
            seen_hashes.add(digest)
            if store_article(payload, source=source_item.source):
                added += 1
                source_added += 1
        if source_added:
            per_source[connector.spec.name] = source_added

    prune_old_articles()
    db.set_state("last_news_refresh", now_local().isoformat())
    detail = f"{added} new of {seen} seen across {len(connectors)} source(s); {duplicates} in-run duplicate(s)"
    db.record_job("news_refresh", "success", detail, started_at=started)
    return {
        "seen": seen,
        "added": added,
        "duplicates": duplicates,
        "sources": len(connectors),
        "feeds": len(connectors),
        "per_source": per_source,
        "at": now_local().isoformat(),
    }


def prune_old_articles(days: Optional[int] = None) -> int:
    """Drop articles older than the lookback window to keep correlation focused."""
    cutoff = (now_local() - timedelta(days=days or settings.news_lookback_days * 3)).isoformat()
    removed = db.execute("DELETE FROM news_articles WHERE published_at < ?", (cutoff,))
    if removed:
        db.execute("DELETE FROM correlations WHERE news_id NOT IN (SELECT id FROM news_articles)")
    return removed


def recent_articles(limit: int = 100, theme: Optional[str] = None) -> List[Dict[str, Any]]:
    if theme:
        rows = db.query(
            "SELECT * FROM news_articles WHERE themes LIKE ? ORDER BY published_at DESC LIMIT ?",
            (f"%{theme}%", limit),
        )
    else:
        rows = db.query("SELECT * FROM news_articles ORDER BY published_at DESC LIMIT ?", (limit,))
    return db.rows_to_dicts(rows)


if __name__ == "__main__":  # pragma: no cover
    print(refresh_news())
