"""Tests for the v15 internal-knowledge-priority and minimum-evidence rules.

These pin the exact failures visible in the W32/W33 roadmaps: calendar events and LinkedIn
posts being treated as the "supporting publication", loose semantic neighbours passing as
evidence, comms staff surfacing as the "expert", and one event recommended on several days.
"""
from database import db
from planner import editorial as ed


# --------------------------------------------------------------------------- #
# Evidence classification & internal noise                                     #
# --------------------------------------------------------------------------- #


def test_evidence_kind_classifies_sources():
    assert ed.evidence_kind({"source_type": "linkedin"}) == "linkedin"
    assert ed.evidence_kind({"source_type": "calendar"}) == "event"
    assert ed.evidence_kind({"source_type": "pdf"}) == "publication"
    assert ed.evidence_kind({"source_type": "website"}) == "publication"
    assert ed.evidence_kind({"source_type": "website", "doc_uuid": "x"}, {"x"}) == "oped"


def test_internal_noise_detected():
    noise = ["red scrub", "aiforward"]
    assert ed.is_internal_noise_text("#ThursdaysAtTakshashila #Tankscrub chaired by Anupam", noise)
    assert ed.is_internal_noise_text("Office Holiday - Kannada Rajyotsava", noise)
    assert ed.is_internal_noise_text("[Research++] Brainstorming on Policing Drones", noise)
    assert not ed.is_internal_noise_text("India's semiconductor strategy explained", noise)


# --------------------------------------------------------------------------- #
# Publication relevance (topical, not just nearby in vector space)             #
# --------------------------------------------------------------------------- #


def test_publication_relevance_requires_topic_compatibility():
    article = {"headline": "Kerala rains: death toll rises to 25", "summary": "kerala floods disaster",
               "themes": db.dumps(["Climate & Energy"])}
    # An unrelated West Asia war paper is a stray neighbour, not support (different theme).
    war = {"title": "India's Response to the West Asian War", "themes": ["West Asia"], "rerank_score": 0.9}
    assert ed.publication_is_relevant(article, war) is False
    # Same theme but no shared subject and a weak score → still rejected (topic-incompatible).
    blocs = {"title": "Sectoral Plurilateral Blocs", "themes": ["Climate & Energy"],
             "keywords": ["plurilateral", "trade"], "rerank_score": 0.25}
    assert ed.publication_is_relevant(article, blocs) is False
    # Same theme AND a shared content word (kerala/floods) → relevant.
    flood_kw = {"title": "Managing India's monsoon flood risk", "themes": ["Climate & Energy"],
                "keywords": ["kerala", "floods", "disaster"], "rerank_score": 0.2}
    assert ed.publication_is_relevant(article, flood_kw) is True
    # Same theme AND a confident reranker score → relevant even without an exact shared token.
    flood_score = {"title": "Monsoon resilience brief", "themes": ["Climate & Energy"], "rerank_score": 0.6}
    assert ed.publication_is_relevant(article, flood_score) is True


def test_qualifying_publications_filters_irrelevant():
    article = {"headline": "Aurora Australis over Antarctica", "themes": db.dumps(["Space"])}
    pubs = [
        {"title": "India's Response to the West Asian War", "themes": ["West Asia"], "rerank_score": 0.8},
        {"title": "Some governance brief", "themes": ["Governance & Institutions"], "rerank_score": 0.7},
    ]
    assert ed.qualifying_publications(article, pubs) == []


# --------------------------------------------------------------------------- #
# Minimum-evidence gate                                                        #
# --------------------------------------------------------------------------- #

_ANALYTICS = {"themes": [], "summary": {}}


def _article(theme="Climate & Energy", headline="Heavy rain lashes north Kerala"):
    return {"id": "n1", "headline": headline, "summary": "", "themes": db.dumps([theme]),
            "source": "The Hindu", "url": "https://thehindu.com/x"}


def test_no_publication_evidence_is_never_recommended():
    """LinkedIn/calendar-only stories must not be scheduled, regardless of other factors."""
    policy = {"components": {"theme_fit": 0.9, "research_match": 0.9, "internal_depth": 0.9,
                            "source_quality": 0.92, "recency": 1.0}}
    linkedin_only = [{"title": "All Things Policy podcast", "score": 0.7, "source_type": "linkedin"}]
    a = ed.editorial_assessment(_article(), policy, linkedin_only, _ANALYTICS,
                                has_publication_evidence=False, research_docs=[])
    assert a.bucket == ed.BUCKET_IGNORE
    assert "internal research base" in (a.rejection_reason or "")


def test_with_publication_evidence_can_be_strong():
    policy = {"components": {"theme_fit": 0.9, "research_match": 0.85, "internal_depth": 1.0,
                            "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": "India-Semiconductor-Ecosystem.pdf", "author": "Pranay Kotasthane",
             "themes": ["Semiconductors"], "rerank_score": 0.7, "source_type": "pdf"},
            {"title": "Chip strategy note", "author": "Pranay Kotasthane", "themes": ["Semiconductors"],
             "rerank_score": 0.6, "source_type": "website"}]
    a = ed.editorial_assessment(
        _article("Semiconductors", "India tightens chip export controls"),
        policy, pubs, _ANALYTICS, has_publication_evidence=True, research_docs=pubs,
    )
    assert a.bucket == ed.BUCKET_STRONG
    assert a.suggested_expert == "Pranay Kotasthane"  # grounded in the cited work's author


def test_expert_comes_from_cited_research_not_comms():
    pubs = [{"title": "Rare earths brief", "author": "Shobhankita Reddy", "themes": ["Semiconductors"],
             "rerank_score": 0.6, "source_type": "pdf"}]
    assert ed.infer_author_from_docs(pubs, ["Semiconductors"]) == "Shobhankita Reddy"
    # Junk author names are rejected even if present on a doc.
    junk = [{"title": "x", "author": "Takshashila Institution", "themes": ["Space"], "source_type": "website"}]
    assert "Unassigned" in ed.infer_author_from_docs(junk, ["A theme with no expert"])


# --------------------------------------------------------------------------- #
# Cross-day duplicate clustering                                               #
# --------------------------------------------------------------------------- #


def test_same_event_across_headlines_clusters():
    arts = [
        {"id": "y1", "headline": "Indian vessel MSV Faize Noore Oliya sinks after projectile attack off Yemen coast"},
        {"id": "y2", "headline": "13 Indians rescued as merchant vessel sinks after attack off Yemen coast"},
        {"id": "y3", "headline": "Indian-flagged vessel sinks after projectile attack off Yemen; crew rescued"},
        {"id": "s1", "headline": "India tightens semiconductor export controls"},
    ]
    clusters = ed.cluster_candidates(arts)
    sizes = sorted(len(c) for c in clusters)
    assert sizes == [1, 3]  # the three Yemen reports collapse into one recommendation
