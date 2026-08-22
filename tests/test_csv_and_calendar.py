"""Tests for the LinkedIn CSV upgrade and the Google Calendar service-account integration."""
from pathlib import Path

import pytest

from database import db


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "cc.sqlite3")
    db.close_connection()
    db.init_db(tmp_path / "cc.sqlite3")
    yield
    db.close_connection()


# ---------------------------------------------------------- column resolver --
def test_column_resolver_maps_synonyms_and_handles_missing():
    from ingest.csv_schema import ColumnResolver

    header = ["post_id", "url", "clean_text", "author", "reactions", "content_hash"]
    resolver = ColumnResolver(header)
    assert resolver.has("text")
    assert resolver.get({"clean_text": "hello"}, "text") == "hello"
    assert resolver.get({"reactions": "9"}, "reactions") == "9"
    # A missing logical field resolves to None, not an error.
    assert not resolver.has("title")
    assert resolver.get({}, "title", default="x") == "x"


def test_column_resolver_is_case_insensitive():
    from ingest.csv_schema import ColumnResolver

    resolver = ColumnResolver(["Post_Text", "URL"])
    assert resolver.get({"Post_Text": "body"}, "text") == "body"


# --------------------------------------------------------------- csv ingest --
def _write_csv(path: Path, rows, header):
    import csv

    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def test_csv_ingest_captures_text_and_metadata(temp_db, tmp_path):
    from ingest.linkedin_ingest import ingest_scraped_posts

    header = ["post_id", "url", "clean_text", "author", "reactions", "comments",
              "hashtags", "language", "published_timestamp", "content_hash", "word_count"]
    rows = [{
        "post_id": "111", "url": "https://www.linkedin.com/feed/update/urn:li:activity:111/",
        "clean_text": "India's semiconductor strategy needs a fabrication roadmap and talent pipeline.",
        "author": "The Takshashila Institution", "reactions": "42", "comments": "5",
        "hashtags": "#semiconductors, #policy", "language": "en",
        "published_timestamp": "2026-07-27T10:00:00+00:00", "content_hash": "hash-111", "word_count": "11",
    }]
    csv_path = tmp_path / "posts.csv"
    _write_csv(csv_path, rows, header)

    result = ingest_scraped_posts(csv_path)
    assert result["posts"] == 1

    doc = db.query_one("SELECT title, body, metadata FROM documents WHERE source_type='linkedin'")
    assert doc is not None
    assert "semiconductor" in doc["body"].lower()          # full text captured, not just a title
    import json
    meta = json.loads(doc["metadata"])
    assert meta["hashtags"] == ["#semiconductors", "#policy"]
    assert meta["engagement"]["likes"] == 42.0
    assert meta["language"] == "en"
    assert meta["content_hash"] == "hash-111"


def test_csv_ingest_is_incremental_and_dedupes(temp_db, tmp_path):
    from ingest.linkedin_ingest import ingest_scraped_posts

    header = ["post_id", "url", "clean_text", "content_hash", "word_count"]
    rows = [{
        "post_id": "222", "url": "https://www.linkedin.com/feed/update/urn:li:activity:222/",
        "clean_text": "A post about India space policy and ISRO reforms going forward.",
        "content_hash": "hash-222", "word_count": "10",
    }]
    csv_path = tmp_path / "posts.csv"
    _write_csv(csv_path, rows, header)

    first = ingest_scraped_posts(csv_path)
    assert first["posts"] == 1
    # Re-running the identical file reprocesses nothing (incremental via content hash).
    second = ingest_scraped_posts(csv_path)
    assert second["posts"] == 0
    assert second["unchanged"] == 1


def test_csv_ingest_drops_short_posts(temp_db, tmp_path):
    from config.settings import settings
    from ingest.linkedin_ingest import ingest_scraped_posts

    settings.linkedin_min_words = 5
    header = ["post_id", "url", "clean_text", "content_hash", "word_count"]
    rows = [{"post_id": "333", "url": "https://www.linkedin.com/feed/update/urn:li:activity:333/",
             "clean_text": "too short", "content_hash": "h3", "word_count": "2"}]
    csv_path = tmp_path / "posts.csv"
    _write_csv(csv_path, rows, header)
    result = ingest_scraped_posts(csv_path)
    assert result["posts"] == 0
    assert result["skipped_short"] == 1


# --------------------------------------------------- calendar API adapter ----
def test_flatten_api_event_maps_nested_fields():
    from ingest.gcal_source import _flatten_api_event

    raw = {
        "kind": "calendar#event", "id": "ev1", "status": "confirmed",
        "summary": "AI Policy Workshop", "description": "A workshop on AI governance.",
        "location": "Bengaluru",
        "start": {"dateTime": "2026-08-01T10:00:00+05:30", "timeZone": "Asia/Kolkata"},
        "end": {"dateTime": "2026-08-01T12:00:00+05:30"},
        "organizer": {"email": "org@takshashila.org.in", "displayName": "Org Name"},
        "attendees": [{"email": "a@x.com", "displayName": "A"}, {"email": "b@x.com"}],
        "recurringEventId": "series1",
        "conferenceData": {"entryPoints": [{"uri": "https://meet.google.com/abc"}]},
    }
    flat = _flatten_api_event(raw)
    assert flat["title"] == "AI Policy Workshop"
    assert flat["start"] == "2026-08-01T10:00:00+05:30"
    assert flat["organizer"] == "Org Name"
    assert flat["attendees"] == ["A", "b@x.com"]
    assert flat["recurring"] is True
    assert flat["meeting_link"] == "https://meet.google.com/abc"


def test_flatten_api_event_handles_all_day():
    from ingest.gcal_source import _flatten_api_event

    flat = _flatten_api_event({"id": "e2", "summary": "Holiday", "start": {"date": "2026-08-15"}, "end": {"date": "2026-08-16"}})
    assert flat["all_day"] is True
    assert flat["start"] == "2026-08-15"


def test_api_event_flows_through_existing_pipeline(temp_db):
    """An API event must land in the same events table and documents table as file exports."""
    from ingest.calendar_ingest import _mirror_event_document, normalise_event
    from ingest.gcal_source import _flatten_api_event

    raw = {
        "kind": "calendar#event", "id": "ev-pipeline", "status": "confirmed",
        "summary": "Defence lecture on Indo-Pacific", "description": "Strategic affairs talk.",
        "start": {"dateTime": "2026-08-05T15:00:00+05:30"}, "end": {"dateTime": "2026-08-05T16:00:00+05:30"},
        "organizer": {"displayName": "Speaker"},
    }
    row = normalise_event(_flatten_api_event(raw), source_file="gcal:test")
    db.upsert("events", row, conflict_key="id")
    _mirror_event_document(row)

    doc = db.query_one("SELECT source_type, body FROM documents WHERE uuid = 'event::ev-pipeline'")
    assert doc is not None
    assert doc["source_type"] == "calendar"
    assert "Indo-Pacific" in doc["body"]


def test_calendar_status_shape(temp_db):
    from ingest.gcal_source import calendar_status

    status = calendar_status()
    for key in ("enabled", "configured", "calendar_id", "events_indexed", "upcoming_events", "last_sync"):
        assert key in status


def test_sync_calendar_not_configured_is_graceful(temp_db, monkeypatch):
    from config.settings import settings
    from ingest.gcal_source import sync_calendar

    monkeypatch.setattr(settings, "gcal_calendar_id", "")
    result = sync_calendar()
    assert result["status"] == "not_configured"
    assert result["ingested"] == 0


# ------------------------------------------------ metadata-filtered retrieval --
def test_retriever_filters_by_source_type(temp_db):
    from ingest.linkedin_ingest import ingest_scraped_posts
    from knowledge_base.builder import build_embeddings, rebuild_chunks
    from rag.retriever import Retriever

    header = ["post_id", "url", "clean_text", "content_hash", "word_count"]
    _write_csv(
        Path(str(temp_db) if False else "/tmp/_li_filter.csv"),
        [{"post_id": "900", "url": "https://www.linkedin.com/feed/update/urn:li:activity:900/",
          "clean_text": "Geospatial policy and GeoAI for India's digital public infrastructure.",
          "content_hash": "h900", "word_count": "10"}],
        header,
    )
    ingest_scraped_posts(Path("/tmp/_li_filter.csv"))
    rebuild_chunks()
    build_embeddings(force=True, provider="hashing")

    hits = Retriever().retrieve("geospatial policy", top_k=5, filters={"source_types": ["linkedin"]})
    assert all(h.source_type == "linkedin" for h in hits)
