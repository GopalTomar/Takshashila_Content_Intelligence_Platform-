"""LinkedIn analytics ingestion.

Two exports are supported and merged on the LinkedIn activity URN:

* the official page export (`.xlsx`) — sheets `All posts` (post title, impressions,
  clicks, CTR, likes, comments, reposts, engagement rate) and `Metrics` (daily totals);
* a scraped post inventory (`.csv`) — post type, word count, image/document counts,
  hashtags, reactions.

Where the two disagree on a metric the official export wins; the CSV only fills gaps.
"""
from __future__ import annotations

import csv
import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from config.settings import settings
from database import db
from utils.dates import now_local, parse_datetime
from utils.logging_utils import get_logger
from utils.text import (
    dedupe_preserve_order,
    detect_themes,
    extract_hashtags,
    extract_organisations,
    extract_proper_nouns,
    extract_urls,
    keywords as extract_keywords,
    normalise_whitespace,
    reading_time_minutes,
    sanitise_text,
    summarise,
    weighted_themes,
    word_count,
)

log = get_logger(__name__)

ACTIVITY_RE = re.compile(r"(?:activity|ugcPost|share|inAppPromotion)[:\-](\d+)")


def _stable_key(*parts: Any) -> str:
    """A deterministic key for posts that carry no LinkedIn activity URN.

    Python's built-in hash() is salted per process, so using it here produced a new key
    on every ingest and silently duplicated several hundred rows. blake2b is stable
    across runs and machines.
    """
    blob = "||".join(normalise_whitespace(str(part or "")).lower() for part in parts)
    return "t:" + hashlib.blake2b(blob.encode("utf-8"), digest_size=8).hexdigest()


def _activity_key(url: str | None, post_id: str | None = None) -> Optional[str]:
    match = ACTIVITY_RE.search(url or "")
    if match:
        return match.group(1)
    if post_id and str(post_id).strip().isdigit():
        return str(post_id).strip()
    return None


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def _int(value: Any) -> Optional[int]:
    number = _num(value)
    return int(number) if number is not None else None


def _load_sheet(path: Path, sheet_name: str) -> List[Dict[str, Any]]:
    """Read one sheet of the LinkedIn export. Row 1 is a banner, row 2 the header."""
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("openpyxl is required to read LinkedIn .xlsx exports") from exc

    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if sheet_name not in workbook.sheetnames:
        workbook.close()
        log.warning("Sheet %s missing in %s (found %s)", sheet_name, path.name, workbook.sheetnames)
        return []
    sheet = workbook[sheet_name]
    rows = list(sheet.iter_rows(values_only=True))
    workbook.close()
    if len(rows) < 3:
        return []

    header_index = 0
    for index, row in enumerate(rows[:5]):
        filled = [cell for cell in row if cell not in (None, "")]
        if len(filled) >= 3:
            header_index = index
            break
    headers = [str(cell).strip() if cell is not None else f"col_{i}" for i, cell in enumerate(rows[header_index])]
    records: List[Dict[str, Any]] = []
    for row in rows[header_index + 1:]:
        if all(cell in (None, "") for cell in row):
            continue
        records.append({headers[i]: row[i] for i in range(min(len(headers), len(row)))})
    return records


# --------------------------------------------------------------------------- #
# Official page export delivered as two CSVs                                    #
# --------------------------------------------------------------------------- #
# LinkedIn's page-analytics export can be downloaded as two CSV files rather than
# a single .xlsx workbook: an "All posts" file whose "Post title" column holds the
# *entire* post body (not merely a headline), and a "Metrics" file of daily totals.
# Both carry a one-line human banner above the real header row, so a naive
# csv.DictReader would read the banner as the header and resolve every field to
# nothing. These helpers read them correctly and route the posts through the same
# rich, RAG-ready preprocessing the scraped-CSV path already uses, so the marketing
# team can retrieve any post from the last year by topic, person, policy or theme —
# not just by keyword.

_MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_][\w .'\-]{1,60})")
# The official "All posts" export is recognised by these column names appearing in
# its (second-row) header; the "Metrics" export by its daily-metric columns.
_OFFICIAL_POSTS_MARKERS = {"post title", "post link", "impressions"}
_OFFICIAL_METRICS_MARKERS = {"date", "impressions (total)", "engagement rate (total)"}


def _read_official_csv(path: Path) -> List[Dict[str, Any]]:
    """Read a LinkedIn export CSV, skipping the leading human-readable banner row.

    Row 1 is a sentence describing the file; row 2 is the real header. Rows are
    returned as dicts keyed by the real header, exactly like csv.DictReader would
    have done had the banner not been present.
    """
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if len(rows) < 2:
        return []
    # Find the header row: the first row with >= 3 non-empty cells. In practice this
    # is row index 1 (the banner is row 0), but scanning keeps it robust to variants.
    header_index = 0
    for index, row in enumerate(rows[:4]):
        if sum(1 for cell in row if str(cell).strip()) >= 3:
            header_index = index
            break
    header = [str(cell).strip() for cell in rows[header_index]]
    records: List[Dict[str, Any]] = []
    for row in rows[header_index + 1:]:
        if not any(str(cell).strip() for cell in row):
            continue
        records.append({header[i]: (row[i] if i < len(row) else "") for i in range(len(header))})
    return records


def _header_signature(path: Path) -> set[str]:
    """The lower-cased header cells of an export CSV (from row 2), for detection."""
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = []
            for _index, row in enumerate(csv.reader(handle)):
                rows.append([str(cell).strip().lower() for cell in row])
                if len(rows) >= 3:
                    break
    except OSError:
        return set()
    for row in rows[:3]:
        cells = {cell for cell in row if cell}
        if len(cells) >= 3:
            return cells
    return set()


def is_official_posts_csv(path: Path) -> bool:
    """True if the CSV is the official 'All posts' page export (with full post text)."""
    header = _header_signature(path)
    return _OFFICIAL_POSTS_MARKERS.issubset(header)


def is_official_metrics_csv(path: Path) -> bool:
    """True if the CSV is the official daily 'Metrics' page export."""
    header = _header_signature(path)
    return _OFFICIAL_METRICS_MARKERS.issubset(header)


def _mentions_from_text(text: str) -> List[str]:
    """Best-effort @-mentions from post text. LinkedIn exports often render mentions
    as plain names, so this captures the explicit @handle form where present."""
    return dedupe_preserve_order([m.strip() for m in _MENTION_RE.findall(text or "") if m.strip()])


def build_linkedin_representation(title: str, body_text: str) -> Dict[str, Any]:
    """Derive the rich, searchable representation of a post from its text alone.

    Everything here is computed from the post's own words with the platform's existing,
    tested extractors — nothing is invented. Returned keys: summary, keywords, themes,
    mission_tags, policy_domains, research_domains, semantic_tags, hashtags, mentions,
    external_links, organisations, entities, reading_time_seconds, searchable_text.
    """
    from config.mission import mission_theme_priority

    text = (body_text or "").strip()
    headline = (title or "").strip()
    themes = weighted_themes(headline, text) or detect_themes(text)
    kws = extract_keywords(f"{headline}\n{text}", top_n=15)
    hashtags = extract_hashtags(text)
    mentions = _mentions_from_text(text)
    links = extract_urls(text)
    orgs = extract_organisations(text)
    proper = extract_proper_nouns(text, top_n=20)

    # Mission alignment, grounded in the institution's own agenda (config/mission.py).
    mission_tags = [t for t in themes if mission_theme_priority(t) >= 0.5]
    policy_domains = [t for t in themes if mission_theme_priority(t) >= 0.6]
    research_domains = [t for t in themes if mission_theme_priority(t) >= 0.8]

    # Semantic tag set for retrieval/faceting: themes + salient keywords + named entities.
    semantic_tags = dedupe_preserve_order(
        [*themes, *[k for k in kws[:10]], *orgs[:6], *proper[:6]]
    )[:24]

    summary = summarise(text) or (text[:400] if text else headline)
    # A compact, structured line appended to the body improves lexical recall for
    # topic/person/policy queries without distorting the readable post text.
    searchable_text = "\n".join(
        part
        for part in [
            text,
            ("Themes: " + ", ".join(themes)) if themes else "",
            ("Topics: " + ", ".join(kws[:10])) if kws else "",
            ("Entities: " + ", ".join(dedupe_preserve_order([*orgs, *proper])[:12])) if (orgs or proper) else "",
            ("Mentions: " + ", ".join(mentions)) if mentions else "",
        ]
        if part
    )
    return {
        "summary": summary,
        "keywords": kws,
        "themes": themes,
        "mission_tags": mission_tags,
        "policy_domains": policy_domains,
        "research_domains": research_domains,
        "semantic_tags": semantic_tags,
        "hashtags": hashtags,
        "mentions": mentions,
        "external_links": links,
        "organisations": orgs,
        "entities": dedupe_preserve_order([*orgs, *proper])[:20],
        "reading_time_seconds": int(reading_time_minutes(text) * 60) if text else None,
        "searchable_text": searchable_text,
    }


def ingest_official_posts_csv(path: Path) -> Dict[str, int]:
    """Ingest the official 'All posts' CSV export as a rich, RAG-ready knowledge source.

    Unlike the older content export (which stored only a post's headline and metrics),
    this treats the full post body — which LinkedIn places in the "Post title" column —
    as the document text, derives the complete searchable representation from it, and
    mirrors it into the knowledge base so every post is retrievable by semantic search.
    Duplicates are collapsed on the LinkedIn activity URN and on a content hash, and an
    unchanged post is not reprocessed (incremental).
    """
    records = _read_official_csv(path)
    stored = 0
    skipped_short = 0
    skipped_duplicate = 0
    unchanged = 0
    skipped_summary = 0

    for record in records:
        url = str(record.get("Post link") or "").strip()
        key = _activity_key(url)
        post_type_raw = str(record.get("Post type") or "").strip()
        # The export appends aggregate "Total"/"Sponsored" summary rows with no post
        # link; they are not posts and must never enter the knowledge base.
        if not key and post_type_raw.lower() in {"total", "sponsored", ""}:
            skipped_summary += 1
            continue

        raw_text = str(record.get("Post title") or "")
        body_text = sanitise_text(raw_text)
        if not key and not body_text:
            skipped_summary += 1
            continue
        title = sanitise_text(body_text.split("\n")[0])[:120] if body_text else ""

        words = word_count(body_text)
        if body_text and words < settings.linkedin_min_words:
            skipped_short += 1
            continue

        content_hash = _text_hash(body_text) if body_text else None
        post_key = key or _stable_key(title, record.get("Created date"), record.get("Posted by"))

        existing = db.query_one("SELECT * FROM linkedin_posts WHERE post_key = ?", (post_key,))
        if existing is not None and content_hash and existing["content_hash"] == content_hash:
            unchanged += 1
            continue
        if content_hash and existing is None:
            duplicate = db.query_one(
                "SELECT post_key FROM linkedin_posts WHERE content_hash = ? AND post_key != ?",
                (content_hash, post_key),
            )
            if duplicate:
                skipped_duplicate += 1
                continue

        posted = parse_datetime(record.get("Created date"))
        rep = build_linkedin_representation(title, body_text)
        content_type = str(record.get("Content Type") or "").strip() or None
        n_videos = 1 if (content_type or "").lower() == "video" else None

        row: Dict[str, Any] = {
            "post_key": post_key,
            "post_id": key,
            "url": url or None,
            "title": title or None,
            "body_text": body_text or None,
            "posted_at": posted.isoformat() if posted else None,
            "posted_date": posted.date().isoformat() if posted else None,
            "post_type": post_type_raw or None,
            "content_type": content_type,
            "author": str(record.get("Posted by") or "").strip() or None,
            "audience": str(record.get("Audience") or "").strip() or None,
            "word_count": words,
            "impressions": _num(record.get("Impressions")),
            "views": _num(record.get("Views")),
            "clicks": _num(record.get("Clicks")),
            "ctr": _num(record.get("Click through rate (CTR)")),
            "likes": _num(record.get("Likes")),
            "comments": _num(record.get("Comments")),
            "reposts": _num(record.get("Reposts")),
            "follows": _num(record.get("Follows")),
            "engagement_rate": _num(record.get("Engagement rate")),
            "n_images": None,
            "n_documents": None,
            "n_videos": n_videos,
            "hashtags": db.dumps(rep["hashtags"]),
            "mentions": db.dumps(rep["mentions"]),
            "tagged_people": db.dumps([]),
            "tagged_organizations": db.dumps(rep["organisations"]),
            "external_links": db.dumps(rep["external_links"]),
            "language": None,
            "reading_time_seconds": rep["reading_time_seconds"],
            "content_hash": content_hash,
            "themes": db.dumps(rep["themes"]),
            "source_file": path.name,
            "ingested_at": now_local().isoformat(),
            # rich fields consumed by _mirror_post_document (backward-compatible)
            "kb_summary": rep["summary"],
            "kb_keywords": rep["keywords"],
            "mission_tags": rep["mission_tags"],
            "policy_domains": rep["policy_domains"],
            "research_domains": rep["research_domains"],
            "semantic_tags": rep["semantic_tags"],
            "searchable_text": rep["searchable_text"],
        }
        db.upsert("linkedin_posts", {k: v for k, v in row.items() if not k.startswith(("kb_", "mission_", "policy_", "research_", "semantic_", "searchable_"))}, conflict_key="post_key")
        _mirror_post_document({**(dict(existing) if existing else {}), **row})
        stored += 1

    return {
        "posts": stored,
        "skipped_short": skipped_short,
        "skipped_duplicate": skipped_duplicate,
        "skipped_summary": skipped_summary,
        "unchanged": unchanged,
    }


def ingest_official_metrics_csv(path: Path) -> Dict[str, int]:
    """Ingest the official daily 'Metrics' CSV export into the daily-metrics table.

    This is a per-day aggregate time-series (impressions, clicks, reactions, comments,
    reposts, engagement rate), not per-post data, so it is stored day-by-day and used by
    the dashboard's LinkedIn trend analytics rather than joined onto individual posts.
    """
    records = _read_official_csv(path)
    stored = 0
    for record in records:
        metric_date = parse_datetime(record.get("Date"))
        if not metric_date:
            continue
        row = {
            "metric_date": metric_date.date().isoformat(),
            "impressions_organic": _num(record.get("Impressions (organic)")),
            "impressions_sponsored": _num(record.get("Impressions (sponsored)")),
            "impressions_total": _num(record.get("Impressions (total)")),
            "unique_impressions": _num(record.get("Unique impressions (organic)")),
            "clicks_total": _num(record.get("Clicks (total)")),
            "reactions_total": _num(record.get("Reactions (total)")),
            "comments_total": _num(record.get("Comments (total)")),
            "reposts_total": _num(record.get("Reposts (total)")),
            "engagement_rate": _num(record.get("Engagement rate (total)")),
            "source_file": path.name,
            "ingested_at": now_local().isoformat(),
        }
        db.upsert("linkedin_daily", row, conflict_key="metric_date")
        stored += 1
    return {"daily_metrics": stored}


def ingest_content_export(path: Path) -> Dict[str, int]:
    """Ingest the official LinkedIn page export (posts + daily metrics)."""
    posts = _load_sheet(path, "All posts")
    metrics = _load_sheet(path, "Metrics")
    stored_posts = 0

    for record in posts:
        url = str(record.get("Post link") or "").strip()
        key = _activity_key(url)
        title = sanitise_text(record.get("Post title") or "")
        if not key and not title:
            continue
        posted = parse_datetime(record.get("Created date"))
        row = {
            "post_key": key or _stable_key(title, record.get("Created date"), record.get("Posted by")),
            "post_id": key,
            "url": url or None,
            "title": title,
            "posted_at": posted.isoformat() if posted else None,
            "posted_date": posted.date().isoformat() if posted else None,
            "post_type": str(record.get("Post type") or "").strip() or None,
            "content_type": str(record.get("Content Type") or "").strip() or None,
            "author": str(record.get("Posted by") or "").strip() or None,
            "audience": str(record.get("Audience") or "").strip() or None,
            "word_count": word_count(title),
            "impressions": _num(record.get("Impressions")),
            "views": _num(record.get("Views")),
            "clicks": _num(record.get("Clicks")),
            "ctr": _num(record.get("Click through rate (CTR)")),
            "likes": _num(record.get("Likes")),
            "comments": _num(record.get("Comments")),
            "reposts": _num(record.get("Reposts")),
            "follows": _num(record.get("Follows")),
            "engagement_rate": _num(record.get("Engagement rate")),
            "n_images": None,
            "n_documents": None,
            "hashtags": db.dumps(extract_hashtags(title)),
            "themes": db.dumps(weighted_themes(title, "")),
            "source_file": path.name,
            "ingested_at": now_local().isoformat(),
        }
        db.upsert("linkedin_posts", row, conflict_key="post_key")
        _mirror_post_document(row)
        stored_posts += 1

    stored_metrics = 0
    for record in metrics:
        metric_date = parse_datetime(record.get("Date"))
        if not metric_date:
            continue
        row = {
            "metric_date": metric_date.date().isoformat(),
            "impressions_organic": _num(record.get("Impressions (organic)")),
            "impressions_sponsored": _num(record.get("Impressions (sponsored)")),
            "impressions_total": _num(record.get("Impressions (total)")),
            "unique_impressions": _num(record.get("Unique impressions (organic)")),
            "clicks_total": _num(record.get("Clicks (total)")),
            "reactions_total": _num(record.get("Reactions (total)")),
            "comments_total": _num(record.get("Comments (total)")),
            "reposts_total": _num(record.get("Reposts (total)")),
            "engagement_rate": _num(record.get("Engagement rate (total)")),
            "source_file": path.name,
            "ingested_at": now_local().isoformat(),
        }
        db.upsert("linkedin_daily", row, conflict_key="metric_date")
        stored_metrics += 1

    return {"posts": stored_posts, "daily_metrics": stored_metrics}


def ingest_scraped_posts(path: Path) -> Dict[str, int]:
    """Ingest a scraped LinkedIn post CSV as a first-class RAG knowledge source.

    Columns are resolved by logical field (see ingest.csv_schema), so a richer or renamed
    export ingests without code changes and missing columns are handled gracefully. Each
    post's text is cleaned, normalised and stored as the document body, its rich metadata is
    preserved and made searchable, duplicates are skipped by content hash, and unchanged
    posts are not reprocessed (incremental).
    """
    from ingest.csv_schema import ColumnResolver

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        records = list(reader)

    resolver = ColumnResolver(header)
    stored = 0
    skipped_duplicate = 0
    skipped_short = 0
    unchanged = 0

    for record in records:
        key = _activity_key(resolver.get(record, "url"), resolver.get(record, "post_id"))
        if not key:
            continue

        # Post text is the primary content for RAG; clean and normalise it.
        raw_text = str(resolver.get(record, "text") or "")
        body_text = sanitise_text(raw_text)
        title = str(resolver.get(record, "title") or "").strip()
        if not title and body_text:
            # Derive a headline from the first line/sentence of the post.
            title = sanitise_text(body_text.split("\n")[0])[:120] or body_text[:120]

        words = _int(resolver.get(record, "word_count")) or word_count(body_text)
        if body_text and words < settings.linkedin_min_words:
            skipped_short += 1
            continue

        # Content hash drives dedup and incremental updates. Prefer the scraper's hash;
        # fall back to hashing the cleaned text so posts without a hash column still dedupe.
        content_hash = str(resolver.get(record, "content_hash") or "").strip() or (
            _text_hash(body_text) if body_text else None
        )

        existing = db.query_one("SELECT * FROM linkedin_posts WHERE post_key = ?", (key,))
        # Incremental: an unchanged post (same content hash) is not reprocessed.
        if existing is not None and content_hash and existing["content_hash"] == content_hash:
            unchanged += 1
            continue
        # Dedup: the same content under a different key is skipped.
        if content_hash and existing is None:
            duplicate = db.query_one(
                "SELECT post_key FROM linkedin_posts WHERE content_hash = ? AND post_key != ?",
                (content_hash, key),
            )
            if duplicate:
                skipped_duplicate += 1
                continue

        posted = parse_datetime(resolver.get(record, "published_timestamp"))
        hashtags = _split_multi(resolver.get(record, "hashtags"))
        mentions = _split_multi(resolver.get(record, "mentions"))
        tagged_people = _split_multi(resolver.get(record, "tagged_people"))
        tagged_orgs = _split_multi(resolver.get(record, "tagged_organizations"))
        external_links = _split_multi(resolver.get(record, "external_links"))

        row: Dict[str, Any] = {
            "post_key": key,
            "post_id": str(resolver.get(record, "post_id") or key),
            "url": resolver.get(record, "url") or (existing["url"] if existing else None),
            "title": title or (existing["title"] if existing else None),
            "body_text": body_text or (existing["body_text"] if existing else None),
            "posted_at": posted.isoformat() if posted else (existing["posted_at"] if existing else None),
            "posted_date": posted.date().isoformat() if posted else (existing["posted_date"] if existing else None),
            "post_type": resolver.get(record, "post_type") or (existing["post_type"] if existing else None),
            "author": resolver.get(record, "author") or (existing["author"] if existing else None),
            "word_count": words,
            "n_images": _int(resolver.get(record, "n_images")),
            "n_documents": _int(resolver.get(record, "n_documents")),
            "n_videos": _int(resolver.get(record, "n_videos")),
            "likes": _num(resolver.get(record, "reactions")),
            "comments": _num(resolver.get(record, "comments")),
            "reposts": _num(resolver.get(record, "reposts")),
            "hashtags": db.dumps(hashtags),
            "mentions": db.dumps(mentions),
            "tagged_people": db.dumps(tagged_people),
            "tagged_organizations": db.dumps(tagged_orgs),
            "external_links": db.dumps(external_links),
            "language": (resolver.get(record, "language") or (existing["language"] if existing else None)),
            "reading_time_seconds": _int(resolver.get(record, "reading_time_seconds")),
            "content_hash": content_hash,
            "themes": db.dumps(weighted_themes(title, body_text)),
            "source_file": path.name,
            "ingested_at": now_local().isoformat(),
        }
        # Preserve any metrics the official export already supplied.
        if existing is not None:
            for column in ("impressions", "views", "clicks", "ctr", "engagement_rate", "follows", "content_type", "audience"):
                if existing[column] is not None and row.get(column) is None:
                    row[column] = existing[column]

        db.upsert("linkedin_posts", row, conflict_key="post_key")
        _mirror_post_document({**(dict(existing) if existing else {}), **row})
        stored += 1

    return {
        "posts": stored,
        "skipped_duplicate": skipped_duplicate,
        "skipped_short": skipped_short,
        "unchanged": unchanged,
    }


def _split_multi(value: Any) -> List[str]:
    """Split a delimited string (or pass through a list) into clean tokens."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value).strip()
    if not text or text in {"[]", "{}"}:
        return []
    # Handle JSON-ish lists and simple delimiter-separated strings alike.
    if text.startswith("[") and text.endswith("]"):
        try:
            import json

            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(v).strip() for v in parsed if str(v).strip()]
        except (ValueError, TypeError):
            pass
    return [token.strip() for token in re.split(r"[,;|\n]+", text) if token.strip()]


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8", "ignore")).hexdigest()


def _mirror_post_document(row: Dict[str, Any]) -> None:
    """Published posts become knowledge-base documents so RAG and the planner can cite them.

    The full cleaned post text is the document body (not merely the title), and the post's
    rich metadata — engagement, hashtags, mentions, tagged entities, language, reading time,
    content hash — is preserved on the document so it remains searchable and filterable in
    the vector store.
    """
    body = (row.get("body_text") or row.get("title") or "").strip()
    title = (row.get("title") or "").strip()
    if not body and not title:
        return
    if not title:
        title = body[:120]
    display_title = (title[:120] + "…") if len(title) > 120 else title

    # Richer fields are present when the post came through the official-export path;
    # they are optional, so an absent key leaves prior behaviour unchanged.
    def _listish(value: Any) -> list:
        if isinstance(value, list):
            return value
        return db.loads(value, [])

    metadata = {
        "post_id": row.get("post_id") or row.get("post_key"),
        "post_type": row.get("post_type"),
        "content_type": row.get("content_type"),
        "author": row.get("author"),
        "organization": "The Takshashila Institution",
        "language": row.get("language"),
        "url": row.get("url"),
        "hashtags": db.loads(row.get("hashtags"), []),
        "mentions": db.loads(row.get("mentions"), []),
        "tagged_people": db.loads(row.get("tagged_people"), []),
        "tagged_organizations": db.loads(row.get("tagged_organizations"), []),
        "external_links": db.loads(row.get("external_links"), []),
        "mission_tags": _listish(row.get("mission_tags")),
        "policy_domains": _listish(row.get("policy_domains")),
        "research_domains": _listish(row.get("research_domains")),
        "semantic_tags": _listish(row.get("semantic_tags")),
        "reading_time_seconds": row.get("reading_time_seconds"),
        "engagement": {
            "impressions": row.get("impressions"),
            "clicks": row.get("clicks"),
            "engagement_rate": row.get("engagement_rate"),
            "likes": row.get("likes"),
            "comments": row.get("comments"),
            "reposts": row.get("reposts"),
        },
        "source_platform": "linkedin",
        "content_hash": row.get("content_hash"),
        "ingested_at": row.get("ingested_at") or now_local().isoformat(),
    }

    # Prefer the generated summary/keywords when the official-export path supplied them;
    # otherwise fall back to the previous behaviour exactly.
    doc_summary = row.get("kb_summary") or summarise(body) or body[:400]
    hashtag_list = db.loads(row.get("hashtags"), [])
    kb_keywords = row.get("kb_keywords")
    kb_keywords = kb_keywords if isinstance(kb_keywords, list) else db.loads(kb_keywords, [])
    doc_keywords = dedupe_preserve_order([*hashtag_list, *kb_keywords]) if kb_keywords else hashtag_list

    document = {
        "uuid": f"linkedin::{row['post_key']}",
        "source_type": "linkedin",
        "source_id": row["post_key"],
        "url": row.get("url"),
        "title": display_title,
        "summary": doc_summary,
        "body": body,
        "author": row.get("author"),
        "programme": None,
        "department": "Communications",
        "themes": row.get("themes"),
        "keywords": db.dumps(doc_keywords),
        "entities": db.dumps(
            {
                "mentions": db.loads(row.get("mentions"), []),
                "tagged_people": db.loads(row.get("tagged_people"), []),
                "tagged_organizations": db.loads(row.get("tagged_organizations"), []),
            }
        ),
        "created_at": row.get("posted_at"),
        "modified_at": row.get("posted_at"),
        "ingested_at": now_local().isoformat(),
        "content_hash": row.get("content_hash"),
        "metadata": db.dumps(metadata),
    }
    db.upsert("documents", document, conflict_key="uuid")


def deduplicate_posts() -> Dict[str, int]:
    """Collapse rows duplicated by the earlier unstable key.

    Databases created before the fix contain several copies of every post that lacked a
    LinkedIn activity URN, because the key was derived from Python's salted hash(). The
    surviving row is the one carrying metrics; the rest are removed along with their
    mirrored documents.
    """
    db.init_db()
    before = int(db.scalar("SELECT COUNT(*) FROM linkedin_posts"))
    groups = db.query(
        """SELECT LOWER(TRIM(COALESCE(title,''))) AS norm_title,
                  COALESCE(posted_date,'') AS day,
                  COUNT(*) AS copies
           FROM linkedin_posts
           WHERE post_key LIKE 'title::%' OR post_key LIKE 't:%'
           GROUP BY norm_title, day
           HAVING COUNT(*) > 1"""
    )
    removed = 0
    for group in groups:
        rows = db.query(
            """SELECT post_key, impressions, engagement_rate FROM linkedin_posts
               WHERE LOWER(TRIM(COALESCE(title,''))) = ? AND COALESCE(posted_date,'') = ?
               ORDER BY (impressions IS NULL), impressions DESC, post_key""",
            (group["norm_title"], group["day"]),
        )
        for row in rows[1:]:
            db.execute("DELETE FROM linkedin_posts WHERE post_key = ?", (row["post_key"],))
            db.execute("DELETE FROM documents WHERE uuid = ?", (f"linkedin::{row['post_key']}",))
            removed += 1
    after = int(db.scalar("SELECT COUNT(*) FROM linkedin_posts"))
    if removed:
        log.info("Removed %s duplicate LinkedIn post row(s): %s -> %s", removed, before, after)
    return {"before": before, "removed": removed, "after": after}


def ingest_linkedin(paths: Optional[List[Path]] = None) -> Dict[str, Any]:
    """Ingest every LinkedIn export found in data/raw (or the supplied paths)."""
    db.init_db()
    candidates = [Path(p) for p in paths] if paths else sorted(settings.raw_dir.glob("*"))
    seen_hashes: set[str] = set()
    result = {"xlsx_files": [], "csv_files": [], "posts": 0, "daily_metrics": 0, "skipped_duplicates": []}

    for path in candidates:
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix not in {".xlsx", ".csv"}:
            continue
        # CSV detection is configuration-driven: a file is treated as a LinkedIn export if
        # it matches one of the configured globs (default "*.csv"), rather than a hardcoded
        # filename. Files that are clearly other exports are still skipped below.
        if suffix == ".csv":
            matched = any(path.match(pattern) for pattern in settings.linkedin_csv_globs)
            if not matched:
                continue
        digest = _file_digest(path)
        if digest in seen_hashes:
            result["skipped_duplicates"].append(path.name)
            continue
        seen_hashes.add(digest)

        if suffix == ".xlsx":
            counts = ingest_content_export(path)
            result["posts"] += counts["posts"]
            result["daily_metrics"] += counts["daily_metrics"]
            result["xlsx_files"].append(path.name)
        elif is_official_metrics_csv(path):
            # Daily aggregate time-series (dashboard analytics), not per-post data.
            counts = ingest_official_metrics_csv(path)
            result["daily_metrics"] += counts["daily_metrics"]
            result["csv_files"].append(path.name)
        elif is_official_posts_csv(path):
            # Official page export in CSV form: full post text + rich metrics.
            counts = ingest_official_posts_csv(path)
            result["posts"] += counts["posts"]
            result["csv_files"].append(path.name)
        else:
            # A genuinely scraped post inventory (post text as the content column).
            counts = ingest_scraped_posts(path)
            result["posts"] += counts["posts"]
            result["csv_files"].append(path.name)

    db.set_state("last_linkedin_ingest", now_local().isoformat())
    db.record_job("linkedin_ingest", "success", db.dumps(result))
    result["rows_processed"] = result.pop("posts", 0)
    result["posts"] = int(db.scalar("SELECT COUNT(*) FROM linkedin_posts"))
    result["documents"] = int(db.scalar("SELECT COUNT(*) FROM documents WHERE source_type = 'linkedin'"))
    return result


def _file_digest(path: Path) -> str:
    import hashlib

    digest = hashlib.md5()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


if __name__ == "__main__":  # pragma: no cover
    print(ingest_linkedin())
