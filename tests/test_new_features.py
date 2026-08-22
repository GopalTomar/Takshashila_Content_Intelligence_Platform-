"""Tests for the fixes and features added in this round."""
import pytest

from database import db


# ---------------------------------------------------------------- mojibake --
def test_mojibake_repair():
    from utils.text import fix_mojibake

    assert fix_mojibake("State of AI Governance, 2024 \u00e2\u20ac\u201c Takshashila") == "State of AI Governance, 2024 \u2013 Takshashila"
    assert fix_mojibake("Team \u00e2\u20ac\u201d Institution") == "Team \u2014 Institution"
    assert fix_mojibake("It\u00e2\u20ac\u2122s fine") == "It\u2019s fine"
    # Clean text is left untouched.
    assert fix_mojibake("A normal em\u2014dash") == "A normal em\u2014dash"
    assert fix_mojibake("") == ""
    assert fix_mojibake(None) == ""


def test_normalise_whitespace_repairs_mojibake():
    from utils.text import normalise_whitespace

    assert "\u2013" in normalise_whitespace("2024 \u00e2\u20ac\u201c Takshashila")


# ----------------------------------------------------------------- authors --
def test_author_validation_rejects_non_names():
    from crawler.extractor import _looks_like_person

    assert _looks_like_person("Pranay Kotasthane")
    assert _looks_like_person("Y Nithiyanandam")
    assert not _looks_like_person("Admin")
    assert not _looks_like_person("Finance Executive")
    assert not _looks_like_person('"Bharat Sharma" <bharat.sharma_tf@ashoka.edu.in>')
    assert not _looks_like_person("The Takshashila Institution")
    assert not _looks_like_person("Research Analyst for the Geospatial Programme")
    assert not _looks_like_person("")


def test_split_authors_cleans_bylines_and_emails():
    from crawler.extractor import _split_authors

    assert _split_authors("By Pranay Kotasthane and Arjun Gargeyas") == ["Pranay Kotasthane", "Arjun Gargeyas"]
    assert _split_authors('"Bharat Sharma" <b@ashoka.edu.in>') == ["Bharat Sharma"]
    assert _split_authors("Admin") == []


# ------------------------------------------------------------ decode fix --
def test_fetcher_decodes_utf8_without_charset_header():
    """A UTF-8 body served without a charset header must not be read as Latin-1."""
    from crawler.fetcher import Fetcher

    class FakeResponse:
        content = "Prices rose \u2014 sharply".encode("utf-8")
        headers = {"Content-Type": "text/html"}  # no charset

    assert Fetcher._decode(FakeResponse()) == "Prices rose \u2014 sharply"


def test_fetcher_respects_declared_charset():
    from crawler.fetcher import Fetcher

    class FakeResponse:
        content = "caf\u00e9".encode("utf-8")
        headers = {"Content-Type": "text/html; charset=utf-8"}

    assert Fetcher._decode(FakeResponse()) == "caf\u00e9"


# ------------------------------------------------------- policy relevance --
@pytest.fixture()
def seeded_db(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "policy.sqlite3")
    db.close_connection()
    db.init_db(tmp_path / "policy.sqlite3")
    # A research document on semiconductors so an article can correlate to it.
    db.upsert("documents", {
        "uuid": "doc::chips", "source_type": "website", "url": "https://takshashila.org.in/chips",
        "title": "Semiconductor supply chains", "body": "India semiconductor policy and chip fabrication. " * 40,
        "themes": db.dumps(["Semiconductors"]), "content_type": "Publication",
    }, conflict_key="uuid")
    from knowledge_base.builder import build_embeddings, rebuild_chunks
    rebuild_chunks()
    build_embeddings(force=True, provider="hashing")
    yield
    db.close_connection()


def test_source_tier_classification(seeded_db):
    from news.correlate import _source_tier

    assert _source_tier({"url": "https://pib.gov.in/x", "source": "PIB"})["tier"] == "primary"
    # The Hindu is a Tier A masthead (Pranay's review): it now weighs above generic outlets.
    assert _source_tier({"url": "https://www.thehindu.com/x", "source": "thehindu.com"})["tier"] == "flagship"
    assert _source_tier({"url": "https://www.nytimes.com/x", "source": "NYT"})["tier"] == "flagship"
    # An established national outlet without Tier A status stays "established".
    assert _source_tier({"url": "https://www.livemint.com/x", "source": "Mint"})["tier"] == "established"
    assert _source_tier({"url": "https://news.google.com/rss/x", "source": "Google"})["tier"] == "aggregator"


def test_policy_assessment_scores_a_matching_article(seeded_db):
    from news.correlate import correlate_article

    article = {
        "id": "n-chips", "headline": "India tightens semiconductor export controls",
        "summary": "New chip export rules citing national security and fabrication policy.",
        "url": "https://www.thehindu.com/news/chips.ece", "source": "thehindu.com",
        "published_at": "2026-07-25T10:00:00+05:30", "themes": db.dumps(["Semiconductors"]),
    }
    db.upsert("news_articles", {**article}, conflict_key="id")
    result = correlate_article(article, persist=True)

    assert result.policy is not None
    assert 0.0 <= result.policy["score"] <= 1.0
    assert result.policy["band"] in ("Strong candidate", "Worth considering", "Monitor", "Not a fit")
    assert set(result.policy["components"]) == {"internal_depth", "research_match", "theme_fit", "source_quality", "recency"}
    # The score was persisted for triage.
    stored = db.query_one("SELECT policy_score, policy_band FROM news_articles WHERE id = 'n-chips'")
    assert stored["policy_score"] is not None


def test_policy_triage_ranks_scored_articles(seeded_db):
    from news.correlate import correlate_article, policy_triage, triage_summary

    for index in range(3):
        article = {
            "id": f"n-{index}", "headline": f"Semiconductor development {index}",
            "summary": "Chip fabrication and semiconductor policy in India.",
            "url": f"https://www.thehindu.com/x-{index}.ece", "source": "thehindu.com",
            "published_at": "2026-07-25T10:00:00+05:30", "themes": db.dumps(["Semiconductors"]),
        }
        db.upsert("news_articles", {**article}, conflict_key="id")
        correlate_article(article, persist=True)

    triaged = policy_triage(limit=10)
    assert triaged
    scores = [row["policy_score"] for row in triaged]
    assert scores == sorted(scores, reverse=True)  # ranked, best first
    assert sum(triage_summary().values()) >= 3


# ------------------------------------------------------------- PDF roadmap --
def test_roadmap_pdf_builds():
    from planner.roadmap_pdf import build_roadmap_pdf

    plan = {
        "week": "2026-W30", "week_start": "2026-07-20", "week_end": "2026-07-26",
        "generated_at": "2026-07-26T05:00:00+05:30",
        "inputs": {"events_considered": 4, "correlated_articles": 12, "knowledge_base_documents": 2144},
        "days": [
            {"day": "Monday", "date": "2026-07-20", "items": [
                {"topic": "Explainer: chip controls", "content_type": "Thread", "audience": "Policy",
                 "priority": "Critical", "reason": "Policy fit: Strong candidate.",
                 "evidence": [{"title": "A source", "url": "https://takshashila.org.in/x"}]}
            ], "note": None},
            {"day": "Tuesday", "date": "2026-07-21", "items": [], "note": "No evidence-backed item."},
        ],
    }
    pdf = build_roadmap_pdf(plan, opportunities=[{"theme": "Geospatial", "signal": "under-promoted",
                                                  "reading": "research exists", "posts": 2, "research_items": 40, "events": 3}])
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 1500


# --------------------------------------------------------------- RAG style --
def test_answer_question_accepts_a_style(seeded_db):
    from rag.pipeline import answer_question

    # Without a Groq key this returns the extractive fallback, but must not error on `style`.
    result = answer_question("semiconductor policy", style="detailed")
    assert result.question == "semiconductor policy"
