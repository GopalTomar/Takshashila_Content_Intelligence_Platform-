"""Regression tests for the second-round W32/W33 fixes (Pranay's follow-up review).

Pins the defects visible in the 09-Aug W32/W33 roadmaps:

* Political-rhetoric stories ("Congress calls for defence of Constitution…") reaching Strong
  on abstract-noun wording overlap.
* Weak-research / peripheral-mission stories ("Bengaluru woman rants about rents" → metro
  paper) presented as Strong.
* Junk/mojibake/template supporting titles ('.cdr', '■■■■', 'Takshashila 3.0').
* Mission area taken from a mis-classified news theme (Air-India dope test → "United States").
* Standalone event-promo items and analytics-only "Revisit X" fillers cluttering the plan.
"""
import datetime as dt

import pytest

from database import db
from planner import editorial as ed
from planner import weekly_planner as wp

_ANALYTICS = {"themes": [], "summary": {}}


def _article(theme, headline, summary="", **extra):
    art = {"id": extra.pop("id", "n"), "headline": headline, "summary": summary,
           "themes": db.dumps([theme] if isinstance(theme, str) else list(theme))}
    art.update(extra)
    return art


# --------------------------------------------------------------------------- #
# Political rhetoric is never a must-publish                                    #
# --------------------------------------------------------------------------- #


def test_political_rhetoric_detected():
    assert ed.is_political_rhetoric("Congress calls for defence of Constitution and democracy")
    assert ed.is_political_rhetoric("Vande Mataram row: Kerala's UDF govt again faces allegations")
    assert ed.is_political_rhetoric("Farmers association welcomes TN CM Vijay's move on rivers")
    assert not ed.is_political_rhetoric("India tightens semiconductor export controls")


def test_congress_constitution_rhetoric_not_strong():
    """The W32 #1 item: a party statement matched to a Constitution/national-power paper on
    abstract-noun overlap must not be a Strong Recommendation."""
    article = _article(["Defence & Military", "Governance & Institutions"],
                       "Congress calls for defence of Constitution and democracy in spirit of Quit India movement",
                       source="The Hindu", url="https://www.thehindu.com/x")
    policy = {"components": {"theme_fit": 0.9, "research_match": 0.95, "internal_depth": 1.0,
                             "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": "Democracy, Constitution, and National Power", "themes": ["Governance & Institutions"],
             "keywords": ["democracy", "constitution", "national", "power"], "rerank_score": 0.8, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.bucket != ed.BUCKET_STRONG


# --------------------------------------------------------------------------- #
# Weak research / peripheral mission is never Strong                           #
# --------------------------------------------------------------------------- #


def test_bengaluru_rant_not_strong():
    """A viral rant filed under Urban & Infrastructure (peripheral) matched to a metro-line
    paper must not be Strong — weak research match and a peripheral theme."""
    article = _article("Urban & Infrastructure",
                       "Bengaluru woman rants about sky-rocketing rents, hefty deposits",
                       source="Mint", url="https://www.livemint.com/x")
    policy = {"components": {"theme_fit": 0.35, "research_match": 0.60, "internal_depth": 1.0,
                             "source_quality": 0.80, "recency": 1.0}}
    pubs = [{"title": "Geopolitics-of-Bengalurus-Yellow-Metro-Line.pdf", "themes": ["Urban & Infrastructure"],
             "keywords": ["bengaluru", "metro"], "rerank_score": 0.5, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.bucket != ed.BUCKET_STRONG


def test_peripheral_mission_blocks_strong_even_with_good_research():
    """Strong requires a mission-central theme: strong research in a peripheral theme is at
    most Worth Considering."""
    article = _article("Urban & Infrastructure", "City council revises municipal parking policy",
                       source="The Hindu", url="https://www.thehindu.com/x")
    policy = {"components": {"theme_fit": 0.35, "research_match": 0.85, "internal_depth": 1.0,
                             "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": "Unshackling-India-Cities.pdf", "themes": ["Urban & Infrastructure"],
             "keywords": ["municipal", "parking", "city"], "rerank_score": 0.7, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.bucket != ed.BUCKET_STRONG


def test_central_mission_with_strong_research_is_strong():
    """The guard must not over-fire: a mission-central theme with a strong research match and
    real subject overlap is still Strong."""
    article = _article("China Studies", "China expands naval presence in the South China Sea",
                       summary="china maritime", source="Reuters", url="https://www.reuters.com/x")
    policy = {"components": {"theme_fit": 0.9, "research_match": 0.85, "internal_depth": 1.0,
                             "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": "Decoding China's Approach in the South China Sea", "themes": ["China Studies"],
             "keywords": ["china", "maritime", "south", "sea"], "rerank_score": 0.75, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.bucket == ed.BUCKET_STRONG


# --------------------------------------------------------------------------- #
# Junk / mojibake / template titles                                            #
# --------------------------------------------------------------------------- #


def test_junk_titles_extended():
    assert ed.is_junk_title("Anushka book 3 Sets.cdr")
    assert ed.is_junk_title("Takshashila 3.0")
    assert ed.is_junk_title("Democracy, Constitution ■■■■■ ■■■■■■")
    assert ed.is_junk_title("cover.ai")
    assert not ed.is_junk_title("Decoding China's Approach in the South China Sea")
    assert not ed.is_junk_title("Geopolitics-of-Bengalurus-Yellow-Metro-Line.pdf")


# --------------------------------------------------------------------------- #
# Mission area grounded in cited research, not a mis-classified news theme      #
# --------------------------------------------------------------------------- #


def test_mission_area_comes_from_cited_research():
    """An Air-India operational story mis-tagged 'United States' must take its mission area
    from the airline-industry paper's theme, not the wrong news theme."""
    article = _article("United States", "Air India on pilot dope test reports after flight turbulence",
                       summary="airline turbulence", source="Mint", url="https://www.livemint.com/x")
    policy = {"components": {"theme_fit": 0.6, "research_match": 0.77, "internal_depth": 1.0,
                             "source_quality": 0.80, "recency": 1.0}}
    pubs = [{"title": "Turbulence-Ahead-Indian-Airline-Industry.pdf", "themes": ["Economic Policy"],
             "keywords": ["airline", "aviation", "turbulence"], "rerank_score": 0.6, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.mission_area == "Economic Policy"  # not "United States"


# --------------------------------------------------------------------------- #
# Plan-level: no event-promo items, no analytics "Revisit X" fillers           #
# --------------------------------------------------------------------------- #


@pytest.fixture()
def plan_db(tmp_path, monkeypatch):
    from config.settings import settings
    monkeypatch.setattr(settings, "db_path", tmp_path / "plan.sqlite3")
    db.close_connection()
    db.init_db(tmp_path / "plan.sqlite3")
    # One publishable event in the plan window, and one document, so the calendar path is live.
    db.upsert("events", {
        "id": "e1", "title": "Geospatial Programme public workshop", "description": "public workshop",
        "start_at": "2026-08-12T10:00:00+05:30", "end_at": "2026-08-12T12:00:00+05:30",
        "event_type": "Workshop", "audience": "External", "programme": "Geospatial Programme",
        "themes": db.dumps(["Geospatial"]), "attendee_count": 20,
    }, conflict_key="id")
    db.upsert("documents", {
        "uuid": "doc::geo", "source_type": "pdf", "url": "https://takshashila.org.in/geo.pdf",
        "title": "India Geospatial Policy", "body": "India geospatial policy remote sensing. " * 40,
        "themes": db.dumps(["Geospatial"]), "content_type": "Publication",
    }, conflict_key="uuid")
    from knowledge_base.builder import rebuild_chunks, build_embeddings
    rebuild_chunks(); build_embeddings(force=True, provider="hashing")
    yield
    db.close_connection()


def test_no_event_promo_or_revisit_items(plan_db):
    plan = wp.build_week_plan(reference=dt.datetime(2026, 8, 12), use_llm=False)
    topics = [it["topic"] for day in plan["days"] for it in day["items"]]
    assert not any(t.startswith("Promote:") or t.startswith("Recap:") for t in topics), topics
    assert not any("revisit published work" in t.lower() for t in topics), topics
