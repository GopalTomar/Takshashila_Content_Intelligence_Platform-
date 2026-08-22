"""Tests for the v13 editorial decision engine and planner integration."""
import pytest

from database import db


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "v13.sqlite3")
    db.close_connection()
    db.init_db(tmp_path / "v13.sqlite3")
    yield
    db.close_connection()


# --------------------------------------------------------------------------- #
# Off-topic detection and bucketing                                            #
# --------------------------------------------------------------------------- #


def test_detect_category_flags_off_topic():
    from planner import editorial as ed

    assert ed.detect_category("Family of four killed after car rams into water tanker") in {"crime", "accident"}
    assert ed.detect_category("CWG 2026 India's final medal tally") == "sports"
    assert ed.detect_category("New Bollywood film breaks box office records") == "celebrity"
    assert ed.detect_category("India tightens semiconductor export controls") is None


def test_crime_story_without_policy_angle_is_ignored():
    from planner import editorial as ed

    article = {
        "id": "n1", "headline": "9-year-old boy killed in revenge attack over eve-teasing complaint",
        "summary": "", "themes": db.dumps(["Education & Skilling"]),
        "source": "Hindustan Times", "url": "https://www.hindustantimes.com/x",
    }
    policy = {"components": {"theme_fit": 0.3, "research_match": 0.2, "internal_depth": 0.2,
                            "source_quality": 0.8, "recency": 1.0}}
    related = [{"title": "Some unrelated PDF", "score": 0.2, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, related, {"themes": [], "summary": {}})
    assert a.bucket == ed.BUCKET_IGNORE
    assert a.rejection_reason and "no policy angle" in a.rejection_reason.lower()


def test_strong_policy_story_is_recommended():
    from planner import editorial as ed

    article = {
        "id": "n2", "headline": "India tightens semiconductor export controls citing national security",
        "summary": "chip policy", "themes": db.dumps(["Semiconductors"]),
        "source": "The New York Times", "url": "https://www.nytimes.com/x",
    }
    policy = {"components": {"theme_fit": 0.95, "research_match": 0.8, "internal_depth": 1.0,
                            "source_quality": 0.92, "recency": 1.0}}
    related = [
        {"title": "Semiconductor strategy", "score": 0.7, "source_type": "website"},
        {"title": "Rare earths brief", "score": 0.6, "source_type": "pdf"},
        {"title": "Chip war note", "score": 0.5, "source_type": "website"},
    ]
    a = ed.editorial_assessment(article, policy, related, {"themes": [], "summary": {}})
    assert a.bucket == ed.BUCKET_STRONG
    assert a.confidence == "High"


def test_clickbait_capped_below_strong():
    from planner import editorial as ed

    assert ed.is_clickbait("Copywriter's salary crashed 80% after AI took his job. Internet reacts")
    article = {
        "id": "n3", "headline": "Salary crashed 80% after AI took his job. Internet reacts",
        "summary": "ai jobs", "themes": db.dumps(["Artificial Intelligence"]),
        "source": "Mint", "url": "https://www.livemint.com/x",
    }
    policy = {"components": {"theme_fit": 0.95, "research_match": 0.9, "internal_depth": 1.0,
                            "source_quality": 0.8, "recency": 1.0}}
    related = [{"title": "AI governance", "score": 0.7, "source_type": "website"},
               {"title": "AI adoption", "score": 0.6, "source_type": "pdf"},
               {"title": "AI impact", "score": 0.5, "source_type": "website"}]
    a = ed.editorial_assessment(article, policy, related, {"themes": [], "summary": {}})
    assert a.bucket != ed.BUCKET_STRONG  # clickbait is never a must-publish


# --------------------------------------------------------------------------- #
# Clustering                                                                   #
# --------------------------------------------------------------------------- #


def test_clustering_groups_same_story_across_days():
    from planner import editorial as ed

    arts = [
        {"id": "k1", "headline": "Kerala rains: overnight rain swells rivers in central Travancore"},
        {"id": "k2", "headline": "Kerala rains: heavy rainfall continues in Idukki, dam levels rise"},
        {"id": "s1", "headline": "India tightens semiconductor export controls"},
    ]
    clusters = ed.cluster_candidates(arts)
    sizes = sorted(len(c) for c in clusters)
    assert sizes == [1, 2]  # the two Kerala items cluster; semiconductor stands alone


# --------------------------------------------------------------------------- #
# Author inference                                                             #
# --------------------------------------------------------------------------- #


def test_infer_author_uses_corpus_authorship(temp_db):
    from planner import editorial as ed

    db.upsert("documents", {
        "uuid": "d1", "source_type": "website", "title": "Chip strategy",
        "author": "Pranay Kotasthane", "themes": db.dumps(["Semiconductors"]),
        "body": "x", "summary": "x", "content_hash": "d1",
    }, conflict_key="uuid")
    assert ed.infer_author(["Semiconductors"]) == "Pranay Kotasthane"


def test_infer_author_falls_back_to_curated():
    from planner import editorial as ed

    # No corpus evidence for Space in a fresh map → curated fallback.
    author = ed.infer_author(["Space"])
    assert author != "Unassigned — no in-house expert identified for this theme"


def test_infer_author_unassigned_when_unknown(temp_db):
    from planner import editorial as ed

    assert "Unassigned" in ed.infer_author(["A Theme With No Expert Anywhere"])


def test_generic_author_names_rejected():
    from planner import editorial as ed

    assert ed._clean_author("Takshashila Institution") is None
    assert ed._clean_author("Duarte;Inc. 2014") is None
    assert ed._clean_author("Pranay Kotasthane") == "Pranay Kotasthane"
