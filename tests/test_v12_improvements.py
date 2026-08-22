"""Tests for the v12 improvements.

Covered:
* the official LinkedIn two-CSV export (full post body → RAG-ready documents), including
  detection, dedup of summary rows, incremental re-ingest and daily-metric ingestion;
* the planner's internal-meeting noise filter;
* op-ed ingestion from Takshashila's own listing (retrievable, no partner scraping);
* the flagship source tier and stronger source-quality weighting.
"""
import textwrap
from pathlib import Path

import pytest

from database import db


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "v12.sqlite3")
    db.close_connection()
    db.init_db(tmp_path / "v12.sqlite3")
    yield
    db.close_connection()


# --------------------------------------------------------------------------- #
# LinkedIn official two-CSV export                                             #
# --------------------------------------------------------------------------- #

_POSTS_CSV = textwrap.dedent(
    """\
    Engagement metrics for individual posts. All dates and times are in UTC.,,,,,,,,,,,,,,,,,,,
    Post title,Post link,Post type,Campaign name,Posted by,Created date,Campaign start date,Campaign end date,Audience,Impressions,Views,Offsite Views,Clicks,Click through rate (CTR),Likes,Comments,Reposts,Follows,Engagement rate,Content Type
    "India must build sovereign compute capacity to navigate semiconductor export controls and the geopolitics of AI. This is central to national security and technology policy.",https://www.linkedin.com/feed/update/urn:li:activity:7000000000000000001,Organic,,Sourav Mannaraprayil,07/31/2026,,,All followers,1500,300,,40,0.0266,20,3,2,,0.04,
    "Space power is the next theatre of geopolitics. Satellites and launch capability now shape strategy for India.",https://www.linkedin.com/feed/update/urn:li:activity:7000000000000000002,Organic,,Wini Fred Gurung,07/30/2026,,,All followers,900,180,,25,0.027,12,1,1,,0.03,Video
    ,,Total,,,,,,All followers,999999,,,,,,,,,,
    """
)

_METRICS_CSV = textwrap.dedent(
    """\
    Aggregated engagement metrics over time. All dates and times are in UTC.,,,,,,,,,,,,,,,,,,,
    Date,Impressions (organic),Impressions (sponsored),Impressions (total),Unique impressions (organic),Clicks (organic),Clicks (sponsored),Clicks (total),Reactions (organic),Reactions (sponsored),Reactions (total),Comments (organic),Comments (sponsored),Comments (total),Reposts (organic),Reposts (sponsored),Reposts (total),Engagement rate (organic),Engagement rate (sponsored),Engagement rate (total)
    07/30/2026,900,0,900,400,25,0,25,12,0,12,1,0,1,1,0,1,0.03,0,0.03
    07/31/2026,1500,0,1500,700,40,0,40,20,0,20,3,0,3,2,0,2,0.04,0,0.04
    """
)


def _write(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_official_export_detection(tmp_path):
    from ingest.linkedin_ingest import is_official_metrics_csv, is_official_posts_csv

    posts = _write(tmp_path, "LinkedIn_All posts.csv", _POSTS_CSV)
    metrics = _write(tmp_path, "LinkedIn_Metrics.csv", _METRICS_CSV)
    assert is_official_posts_csv(posts) is True
    assert is_official_metrics_csv(posts) is False
    assert is_official_metrics_csv(metrics) is True
    assert is_official_posts_csv(metrics) is False


def test_official_posts_ingest_populates_body_and_mirrors_documents(temp_db, tmp_path):
    from ingest.linkedin_ingest import ingest_linkedin

    posts = _write(tmp_path, "LinkedIn_All posts.csv", _POSTS_CSV)
    metrics = _write(tmp_path, "LinkedIn_Metrics.csv", _METRICS_CSV)
    result = ingest_linkedin(paths=[posts, metrics])

    # The two real posts are ingested; the aggregate "Total" summary row is skipped.
    assert result["posts"] == 2
    assert result["daily_metrics"] == 2
    assert result["documents"] == 2

    # Every post carries its full body text (previously impossible with the metrics-only path).
    bodies = db.query("SELECT body_text FROM linkedin_posts")
    assert all(row["body_text"] and len(row["body_text"]) > 40 for row in bodies)

    # The mirrored KB document has the full body, a real summary and mission tags.
    doc = db.query_one(
        "SELECT * FROM documents WHERE source_type='linkedin' AND body LIKE '%sovereign compute%'"
    )
    assert doc is not None
    assert "semiconductor" in (doc["body"] or "").lower()
    meta = db.loads(doc["metadata"], {})
    assert meta.get("mission_tags")  # grounded in config/mission.py
    assert "linkedin" in doc["uuid"]


def test_official_posts_ingest_is_incremental(temp_db, tmp_path):
    from ingest.linkedin_ingest import ingest_official_posts_csv

    posts = _write(tmp_path, "LinkedIn_All posts.csv", _POSTS_CSV)
    first = ingest_official_posts_csv(posts)
    assert first["posts"] == 2
    second = ingest_official_posts_csv(posts)
    # Unchanged posts are not reprocessed on a second run.
    assert second["posts"] == 0
    assert second["unchanged"] == 2


def test_build_linkedin_representation_extracts_signals():
    from ingest.linkedin_ingest import build_linkedin_representation

    body = (
        "India's semiconductor strategy needs sovereign compute. #Semiconductors #AI\n"
        "Read more: https://lnkd.in/abc123"
    )
    rep = build_linkedin_representation("India's semiconductor strategy", body)
    assert rep["themes"]
    assert "https://lnkd.in/abc123" in rep["external_links"]
    assert any(tag.lower() in {"semiconductors", "ai"} for tag in rep["hashtags"])
    assert rep["summary"]
    assert rep["reading_time_seconds"] and rep["reading_time_seconds"] > 0


# --------------------------------------------------------------------------- #
# Planner internal-meeting noise filter                                        #
# --------------------------------------------------------------------------- #


def test_planner_drops_internal_meetings_keeps_publishable():
    from planner.weekly_planner import _is_publishable_event as ok

    assert ok({"title": "Red scrub", "event_type": "Other", "audience": "Internal"}) is False
    assert ok({"title": "Weekly team standup", "event_type": "Internal", "audience": "Internal"}) is False
    assert ok({"title": "1:1 with manager", "event_type": "Other", "audience": "Internal"}) is False
    assert ok({"title": "All Things Policy recording", "event_type": "Podcast", "audience": "External"}) is True
    assert ok({"title": "Space Power course", "event_type": "Course", "audience": "External"}) is True
    assert ok({"title": "Expert Dialogue on Semiconductors", "event_type": "Public Event", "audience": "External"}) is True


def test_planner_filter_can_be_disabled(monkeypatch):
    from config.settings import settings
    from planner.weekly_planner import _is_publishable_event as ok

    monkeypatch.setattr(settings, "planner_exclude_internal", False)
    # With the filter off, nothing is dropped.
    assert ok({"title": "Red scrub", "event_type": "Internal", "audience": "Internal"}) is True


# --------------------------------------------------------------------------- #
# Op-ed ingestion                                                              #
# --------------------------------------------------------------------------- #

_OPED_HTML = """
<html><body>
<nav><a href="https://takshashila.org.in/pages/research-areas">Our Research</a></nav>
<h3><a href="https://www.thehindu.com/opinion/op-ed/ai-and-national-security/article1.ece">AI and the national security calculus</a></h3>
<p><a href="https://www.thehindu.com/opinion/op-ed/ai-and-national-security/article1.ece">Mar 11, 2026 Bharath Reddy The Hindu</a></p>
<h3><a href="https://www.hindustantimes.com/opinion/rare-earths-recycling/article2.html">Rare earths sector can do with recycling thrust</a></h3>
<p><a href="https://www.hindustantimes.com/opinion/rare-earths-recycling/article2.html">Feb 1, 2026 Pranay Kotasthane,Tannmay Kumarr Baid Hindustan Times</a></p>
</body></html>
"""


def test_oped_parser_extracts_title_author_date_outlet():
    from ingest.opeds_ingest import parse_opeds_html

    records = {r["url"]: r for r in parse_opeds_html(_OPED_HTML)}
    assert len(records) == 2
    hindu = next(r for r in records.values() if "thehindu" in r["url"])
    assert hindu["title"] == "AI and the national security calculus"
    assert hindu["date"] == "Mar 11, 2026"
    assert hindu["authors"] == "Bharath Reddy"
    assert hindu["outlet"] == "The Hindu"
    # On-site nav links are excluded.
    assert all("takshashila.org.in" not in url for url in records)


def test_oped_ingest_materialises_retrievable_documents(temp_db):
    from ingest.opeds_ingest import ingest_opeds

    result = ingest_opeds(html=_OPED_HTML)
    assert result["found"] == 2
    assert result["stored"] == 2
    assert result["documents"] == 2

    doc = db.query_one("SELECT * FROM documents WHERE department='OpEd' AND title LIKE '%national security%'")
    assert doc is not None
    assert doc["url"].startswith("https://www.thehindu.com")
    meta = db.loads(doc["metadata"], {})
    assert meta.get("content_type") == "OpEd"
    assert meta.get("outlet") == "The Hindu"

    # Re-ingesting the same listing changes nothing (incremental).
    again = ingest_opeds(html=_OPED_HTML)
    assert again["stored"] == 0
    assert again["unchanged"] == 2


def test_oped_classifier_paths_take_precedence_over_news():
    from crawler.extractor import content_type_from_url

    assert content_type_from_url("https://takshashila.org.in/pages/news/") == "OpEd"
    assert content_type_from_url("https://takshashila.org.in/pages/opeds/") == "OpEd"


# --------------------------------------------------------------------------- #
# Source weighting                                                             #
# --------------------------------------------------------------------------- #


def test_flagship_tier_outranks_established():
    from news.correlate import TIER_WEIGHT, _source_tier

    assert TIER_WEIGHT["flagship"] > TIER_WEIGHT["established"]
    nyt = _source_tier({"url": "https://www.nytimes.com/x", "source": "NYT"})
    mint = _source_tier({"url": "https://www.livemint.com/x", "source": "Mint"})
    assert nyt["tier"] == "flagship"
    assert nyt["weight"] > mint["weight"]


def test_new_sources_present_and_tiered():
    from news.sources.registry import load_source_specs

    names = {s.name: s for s in load_source_specs()}
    assert "nyt-world" in names and names["nyt-world"].trust_tier == "flagship"
    assert "brookings" in names and names["brookings"].trust_tier == "flagship"
    # Discontinued/paywalled feeds ship disabled and are validated before use.
    assert names["reuters-world"].enabled is False
