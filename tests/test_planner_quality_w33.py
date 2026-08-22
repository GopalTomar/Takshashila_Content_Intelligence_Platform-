"""Regression tests for the W32/W33 planner-quality fixes (Pranay's review).

Each test pins a specific defect visible in the attached W32/W33 roadmaps so the fix cannot
silently regress:

* NASA "Image of the Day" captions ("Aurora Australis", "Soccer Meets Space Science",
  "Artemis III Crew Announced") surfacing as Strong Recommendations.
* Forced cross-subject matches (an "increase Supreme Court judges" story matched to a
  "Space Activities Regulation Bill") reaching Strong with high confidence.
* The rationale citing a junk auto-title while the shown publication is different — the two
  must name the same document.
* The imagery feeds being reclassified out of the news pool at source.
* Mission priority actually influencing correlation theme-fit.
"""
from database import db
from planner import editorial as ed
import pytest

_ANALYTICS = {"themes": [], "summary": {}}


@pytest.fixture()
def seeded_db(tmp_path, monkeypatch):
    """A minimal on-disk DB with one semiconductor and one urban document, so mission-aware
    theme-fit can be exercised end to end without the network or a full crawl."""
    from config.settings import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "quality.sqlite3")
    db.close_connection()
    db.init_db(tmp_path / "quality.sqlite3")
    db.upsert("documents", {
        "uuid": "doc::chips", "source_type": "website", "url": "https://takshashila.org.in/chips",
        "title": "Semiconductor supply chains", "body": "India semiconductor policy and chip fabrication. " * 40,
        "themes": db.dumps(["Semiconductors"]), "content_type": "Publication",
    }, conflict_key="uuid")
    db.upsert("documents", {
        "uuid": "doc::urban", "source_type": "website", "url": "https://takshashila.org.in/urban",
        "title": "Unshackling India's cities", "body": "Urban infrastructure and municipal governance. " * 40,
        "themes": db.dumps(["Urban & Infrastructure"]), "content_type": "Publication",
    }, conflict_key="uuid")
    yield
    db.close_connection()


def _article(theme, headline, summary="", **extra):
    art = {"id": extra.pop("id", "n"), "headline": headline, "summary": summary,
           "themes": db.dumps([theme] if isinstance(theme, str) else list(theme))}
    art.update(extra)
    return art


# --------------------------------------------------------------------------- #
# Newsworthiness: image captions are not news                                  #
# --------------------------------------------------------------------------- #


def test_nasa_image_detail_url_is_not_newsworthy():
    assert ed.is_newsworthy({"url": "https://www.nasa.gov/image-detail/iss074e0672727/"}) is False
    assert ed.is_newsworthy({"url": "https://www.nasa.gov/image-detail/jsc2026e392659/"}) is False


def test_imagery_source_type_is_not_newsworthy():
    assert ed.is_newsworthy({"source_type": "imagery", "url": "https://example/x"}) is False


def test_ordinary_news_is_newsworthy():
    assert ed.is_newsworthy({"url": "https://www.thehindu.com/news/national/x.ece"}) is True
    assert ed.is_newsworthy({"source_type": "news", "url": "https://www.hindustantimes.com/x"}) is True


def test_aurora_australis_image_is_ignored_not_recommended():
    """The exact W33 item: a NASA image caption filed under Space/Indo-Pacific, with a
    tenuous supporting PDF, must be Ignored — not a 'Worth Considering' explainer."""
    article = _article(["Space", "Indo-Pacific"], "Aurora Australis",
                        url="https://www.nasa.gov/image-detail/iss074e0672727/", source="NASA Earth")
    policy = {"components": {"theme_fit": 0.85, "research_match": 0.6, "internal_depth": 0.5,
                             "source_quality": 1.0, "recency": 1.0}}
    pubs = [{"title": "Financial-Flows-of-the-Blue-Continent.pdf", "themes": ["Indo-Pacific"],
             "keywords": ["antarctica", "finance"], "rerank_score": 0.5, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.bucket == ed.BUCKET_IGNORE
    assert a.rejection_reason and "image" in a.rejection_reason.lower()


def test_soccer_meets_space_image_is_ignored():
    article = _article("Space", "Soccer Meets Space Science",
                       url="https://www.nasa.gov/image-detail/iss074e0349331/", source="NASA Earth")
    policy = {"components": {"theme_fit": 0.85, "research_match": 0.7, "internal_depth": 1.0,
                             "source_quality": 1.0, "recency": 1.0}}
    pubs = [{"title": "Space-power-and-Space-Warfare.pdf", "themes": ["Space"],
             "keywords": ["space", "power"], "rerank_score": 0.6, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.bucket == ed.BUCKET_IGNORE


# --------------------------------------------------------------------------- #
# Forced cross-subject match must not be Strong                                #
# --------------------------------------------------------------------------- #


def test_forced_cross_subject_match_is_not_strong():
    """'Parliament clears Bill to increase number of judges in Supreme Court' must not be a
    Strong Recommendation on the strength of a 'Mobilised Violence' PDF that shares only the
    broad Governance theme — no concrete subject overlap."""
    article = _article("Governance & Institutions",
                       "Parliament clears Bill to increase number of judges in Supreme Court",
                       summary="", source="The Hindu", url="https://www.thehindu.com/x")
    policy = {"components": {"theme_fit": 0.9, "research_match": 0.7, "internal_depth": 1.0,
                             "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": "TDD-Mobilised-Violence-MC-AP-DJ-2018-03.pdf",
             "themes": ["Governance & Institutions"], "keywords": ["violence", "mobilisation"],
             "rerank_score": 0.6, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.bucket != ed.BUCKET_STRONG
    assert a.confidence != "High"


def test_genuine_same_subject_match_is_still_strong():
    """The guard must not over-fire: a real subject match (chip/semiconductor) stays Strong."""
    article = _article("Semiconductors", "India tightens chip export controls",
                       summary="chip policy", source="The New York Times", url="https://www.nytimes.com/x")
    policy = {"components": {"theme_fit": 0.95, "research_match": 0.8, "internal_depth": 1.0,
                             "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": "India-Semiconductor-Ecosystem.pdf", "themes": ["Semiconductors"],
             "keywords": ["semiconductor", "chip", "fabs"], "rerank_score": 0.7, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert a.bucket == ed.BUCKET_STRONG


# --------------------------------------------------------------------------- #
# Rationale and best-publication must name the same document                   #
# --------------------------------------------------------------------------- #


def test_rationale_never_cites_a_junk_title():
    """When the top-scoring evidence doc has a junk auto-title ('Microsoft Word - …'), the
    rationale must skip it and name a real publication, so it agrees with the planner's
    'Best supporting publication'."""
    article = _article("Governance & Institutions",
                       "Parliament clears Bill to increase number of judges in Supreme Court",
                       source="The Hindu", url="https://www.thehindu.com/x")
    policy = {"components": {"theme_fit": 0.9, "research_match": 0.7, "internal_depth": 1.0,
                             "source_quality": 0.92, "recency": 1.0}}
    pubs = [
        {"title": "Microsoft Word - Recommended_Draft_Space_Activities (Regulation)_Bill.docx",
         "themes": ["Space"], "keywords": ["space", "activities"], "rerank_score": 0.7, "source_type": "pdf"},
        {"title": "TDD-Mobilised-Violence-MC-AP-DJ-2018-03.pdf",
         "themes": ["Governance & Institutions"], "keywords": ["violence"], "rerank_score": 0.6, "source_type": "pdf"},
    ]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                has_publication_evidence=True, research_docs=pubs)
    assert "Microsoft Word" not in (a.why_takshashila or "")
    assert "Microsoft Word" not in " ".join(a.marketing_brief.get("evidence_to_cite", []))


# --------------------------------------------------------------------------- #
# Source catalogue: imagery feeds out of the news pool                         #
# --------------------------------------------------------------------------- #


def test_nasa_and_esa_imagery_feeds_are_enabled_but_deweighted():
    """NASA/ESA imagery feeds are kept enabled (still ingested and visible) but assigned the
    'low' trust tier so they carry a small source-quality weight instead of being dropped.

    This replaces the earlier "ship disabled" expectation: the requirement is now to
    de-weight low-signal sources rather than disable them. They keep the imagery
    classification (newsworthy=False) so pure photo captions still cannot be pushed to a
    Strong Recommendation, and 'low' must weigh far less than a flagship masthead.
    """
    from news.sources.registry import DEFAULT_SOURCES
    from news.correlate import _tier_weights

    weights = _tier_weights()
    by_name = {s["name"]: s for s in DEFAULT_SOURCES}
    for name in ("nasa-earth", "esa-earth"):
        assert name in by_name, f"{name} missing from catalogue"
        spec = by_name[name]
        assert spec.get("enabled") is True, f"{name} should ship enabled (de-weighted, not disabled)"
        assert spec.get("source_type") == "imagery"
        assert spec.get("trust_tier") == "low", f"{name} should be on the low trust tier"
        assert (spec.get("options") or {}).get("newsworthy") is False
    # The low tier must be materially weaker than a flagship masthead.
    assert weights["low"] < weights["flagship"]
    assert weights["low"] <= 0.5


# --------------------------------------------------------------------------- #
# Mission priority influences correlation theme-fit                            #
# --------------------------------------------------------------------------- #


def test_mission_priority_lifts_central_theme_fit(seeded_db):
    """A mission-central theme (Semiconductors) must score a higher theme_fit than a
    peripheral one (Urban & Infrastructure) even when the corpus contribution is equal."""
    from news.correlate import assess_policy_relevance, CorrelationResult

    central = {"id": "c", "themes": db.dumps(["Semiconductors"]), "url": "https://x", "source": "x"}
    peripheral = {"id": "p", "themes": db.dumps(["Urban & Infrastructure"]), "url": "https://x", "source": "x"}
    c = assess_policy_relevance(central, CorrelationResult(article=central))
    p = assess_policy_relevance(peripheral, CorrelationResult(article=peripheral))
    assert c["components"]["theme_fit"] > p["components"]["theme_fit"]
