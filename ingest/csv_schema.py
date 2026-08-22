"""Configuration-driven column resolution for scraped CSV exports.

The scraper's column names can change between versions. Rather than hardcode them, this
maps a small set of *logical fields* to a list of candidate column names (synonyms). The
resolver picks the first candidate present in a given CSV, so a new export with renamed or
missing columns still ingests without code changes. An optional JSON override at
data/linkedin_columns.json (or the LINKEDIN_COLUMN_MAP env path) can extend or replace the
candidates entirely, keeping the mapping fully configuration-driven.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

# logical field -> ordered candidate column names (first match wins)
DEFAULT_FIELD_CANDIDATES: Dict[str, List[str]] = {
    "post_id": ["post_id", "id", "activity_id", "urn"],
    "url": ["url", "post_link", "link", "permalink"],
    "title": ["title", "headline"],
    "text": ["clean_text", "post_text", "text", "content", "body", "caption"],
    "author": ["author", "posted_by", "actor", "creator"],
    "organization": ["organization_name", "organization", "org", "company", "page"],
    "organization_url": ["organization_url", "org_url", "company_url"],
    "post_type": ["post_type", "type", "content_type", "media_type"],
    "hashtags": ["hashtags", "tags"],
    "mentions": ["mentions"],
    "tagged_people": ["tagged_people", "people_tagged"],
    "tagged_organizations": ["tagged_organizations", "orgs_tagged", "tagged_orgs"],
    "reactions": ["reactions", "likes", "n_reactions"],
    "comments": ["comments", "n_comments"],
    "reposts": ["reposts", "shares", "n_reposts"],
    "n_images": ["n_images", "image_count", "images"],
    "n_videos": ["n_videos", "video_count", "videos"],
    "n_documents": ["n_documents", "document_count", "documents"],
    "external_links": ["external_links", "links", "outbound_links"],
    "word_count": ["word_count", "words"],
    "char_count": ["char_count", "characters"],
    "reading_time_seconds": ["reading_time_seconds", "reading_time"],
    "language": ["language", "lang"],
    "published_timestamp": ["published_timestamp", "timestamp_absolute", "posted_at", "published_at", "date", "created_date"],
    "scraped_timestamp": ["scraped_timestamp", "scrape_time"],
    "relative_date": ["relative_date"],
    "source": ["source"],
    "source_platform": ["source_platform", "platform"],
    "content_hash": ["content_hash", "hash", "checksum"],
    "is_repost": ["is_repost", "repost"],
    "is_event": ["is_event"],
    "is_announcement": ["is_announcement"],
    "pinned": ["pinned"],
}


def _load_overrides() -> Dict[str, List[str]]:
    path = Path(os.environ.get("LINKEDIN_COLUMN_MAP", "")) if os.environ.get("LINKEDIN_COLUMN_MAP") else Path("data/linkedin_columns.json")
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {key: list(value) for key, value in payload.items() if isinstance(value, list)}
    except (json.JSONDecodeError, OSError):
        return {}


class ColumnResolver:
    """Resolve logical fields to the actual columns present in a CSV header."""

    def __init__(self, header: List[str], overrides: Optional[Dict[str, List[str]]] = None):
        # Case-insensitive lookup of the real header names.
        self._by_lower = {str(name).strip().lower(): name for name in header}
        candidates = {field: list(names) for field, names in DEFAULT_FIELD_CANDIDATES.items()}
        for field, names in {**_load_overrides(), **(overrides or {})}.items():
            candidates[field] = list(names) + candidates.get(field, [])
        self._resolved: Dict[str, Optional[str]] = {}
        for field, names in candidates.items():
            self._resolved[field] = next(
                (self._by_lower[name.lower()] for name in names if name.lower() in self._by_lower),
                None,
            )

    def has(self, field: str) -> bool:
        return self._resolved.get(field) is not None

    def get(self, record: Dict[str, Any], field: str, default: Any = None) -> Any:
        """Return the value of a logical field from a CSV record, or default if absent."""
        column = self._resolved.get(field)
        if column is None:
            return default
        value = record.get(column)
        if value is None or (isinstance(value, str) and not value.strip()):
            return default
        return value

    def resolved_map(self) -> Dict[str, Optional[str]]:
        return dict(self._resolved)
