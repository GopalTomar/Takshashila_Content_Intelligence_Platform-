"""Tests for v17 editorial-intelligence features: Mon–Fri calendar, explainable confidence,
editorial angle, priority, expert-with-reason, format diversity, and the marketing brief."""
from database import db
from planner import editorial as ed
from planner import weekly_planner as wp


# --------------------------------------------------------------------------- #
# Author quality — the "Winona" fix                                            #
# --------------------------------------------------------------------------- #


def test_single_word_junk_author_rejected_full_name_kept():
    assert ed._clean_author("Winona") is None
    assert ed._clean_author("Nitin") is None
    assert ed._clean_author("Pranay Kotasthane") == "Pranay Kotasthane"
    assert ed._clean_author("Y Nithiyanandam") == "Y Nithiyanandam"
    assert ed._clean_author("Takshashila Institution") is None


# --------------------------------------------------------------------------- #
# Explainable confidence, angle, priority                                      #
# --------------------------------------------------------------------------- #

_ANALYTICS = {"themes": [], "summary": {}}


def _semiconductor_case():
    article = {"id": "n1", "headline": "India tightens semiconductor export controls",
               "summary": "chip policy", "themes": db.dumps(["Semiconductors"])}
    policy = {"components": {"theme_fit": 0.9, "research_match": 0.9, "internal_depth": 1.0,
                            "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": "India-Semiconductor-Ecosystem.pdf", "author": "Pranay Kotasthane",
             "themes": ["Semiconductors"], "keywords": ["semiconductor", "fabs"],
             "rerank_score": 0.7, "source_type": "pdf"}]
    return article, policy, pubs


def test_confidence_is_explainable_and_overall_present():
    article, policy, pubs = _semiconductor_case()
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS, has_publication_evidence=True, research_docs=pubs)
    assert a.overall_confidence is not None and 0 <= a.overall_confidence <= 100
    for key in ("Research match", "Topic compatibility", "Mission alignment", "Source quality"):
        assert key in a.confidence_breakdown
        assert 0 <= a.confidence_breakdown[key] <= 100


def test_editorial_angle_is_perspective_not_restatement():
    article, policy, pubs = _semiconductor_case()
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS, has_publication_evidence=True, research_docs=pubs)
    # The angle is Takshashila's perspective, not a restatement of the headline. It now names the
    # specific research subject ("research on semiconductor …") when there is a concrete match,
    # or falls back to a mission lens ("sovereignty …"). Either is a perspective.
    angle = (a.editorial_angle or "").lower()
    assert angle and ("takshashila's research" in angle or "sovereignty" in angle)
    assert a.editorial_angle != article["headline"]


def test_editorial_priority_assigned():
    article, policy, pubs = _semiconductor_case()
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS, has_publication_evidence=True, research_docs=pubs)
    assert a.editorial_priority and a.editorial_priority.startswith("P")


def test_expert_has_reason_and_comes_from_cited_research():
    article, policy, pubs = _semiconductor_case()
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS, has_publication_evidence=True, research_docs=pubs)
    assert a.suggested_expert == "Pranay Kotasthane"
    assert a.expert_reason and "cited" in a.expert_reason.lower()


def test_marketing_brief_populated():
    article, policy, pubs = _semiconductor_case()
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS, has_publication_evidence=True, research_docs=pubs)
    brief = a.marketing_brief
    assert brief["editorial_hook"]
    assert brief["evidence_to_cite"] == ["India-Semiconductor-Ecosystem.pdf"]
    assert brief["target_audience"]
    assert brief["why_now"]


def test_no_brief_for_ignored_items():
    article = {"id": "n2", "headline": "Local cricket match result", "summary": "",
               "themes": db.dumps(["Education & Skilling"])}
    a = ed.editorial_assessment(article, {}, [], _ANALYTICS, has_publication_evidence=False, research_docs=[])
    assert a.bucket == ed.BUCKET_IGNORE
    assert a.marketing_brief == {}


# --------------------------------------------------------------------------- #
# Weekly calendar: Monday–Friday + format diversity                            #
# --------------------------------------------------------------------------- #


def test_weekdays_are_monday_to_friday_only():
    assert wp.WEEKDAYS == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    assert "Saturday" not in wp.WEEKDAYS and "Sunday" not in wp.WEEKDAYS


def test_format_rotation_diversifies():
    used: dict = {}
    formats = [wp._diverse_format("Semiconductors", used) for _ in range(4)]
    # The same mission should not yield the identical format four times running.
    assert len(set(formats)) > 1


def test_junk_title_never_cited_in_brief():
    article = {"id": "n3", "headline": "India chip policy", "summary": "",
               "themes": db.dumps(["Semiconductors"])}
    policy = {"components": {"theme_fit": 0.9, "research_match": 0.9, "internal_depth": 1.0,
                            "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": "PowerPoint Presentation", "author": "Pranay Kotasthane",
             "themes": ["Semiconductors"], "keywords": ["semiconductor"], "rerank_score": 0.7, "source_type": "pdf"}]
    a = ed.editorial_assessment(article, policy, pubs, _ANALYTICS, has_publication_evidence=True, research_docs=pubs)
    assert "PowerPoint Presentation" not in a.marketing_brief.get("evidence_to_cite", [])
