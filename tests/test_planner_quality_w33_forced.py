"""Regression tests for the third-round fixes — the W33 forced matches Pranay listed.

Each pins a specific "evidence found but not a real editorial connection" case that reached a
recommendation on broad-field overlap, and asserts it is now rejected as generic overlap.
Also pins that genuine specific matches survive, and that broad-field words alone are not a
subject connection.
"""
import datetime as dt

import pytest

from database import db
from planner import editorial as ed

_ANALYTICS = {"themes": [], "summary": {}}


def _article(theme, headline, summary="", **extra):
    art = {"id": extra.pop("id", "n"), "headline": headline, "summary": summary,
           "themes": db.dumps([theme] if isinstance(theme, str) else list(theme))}
    art.update(extra)
    return art


def _assess(article, research_match, mission, pub_title, pub_themes, pub_keywords):
    policy = {"components": {"theme_fit": mission, "research_match": research_match,
                             "internal_depth": 1.0, "source_quality": 0.92, "recency": 1.0}}
    pubs = [{"title": pub_title, "themes": pub_themes, "keywords": pub_keywords,
             "rerank_score": research_match, "source_type": "pdf"}]
    return ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                   has_publication_evidence=True, research_docs=pubs)


# --------------------------------------------------------------------------- #
# Broad field words are not a specific subject                                 #
# --------------------------------------------------------------------------- #


def test_broad_field_words_are_not_subject_overlap():
    art = _article("Defence & Military", "Makkah Joint Defence Agreement reshapes Gulf security")
    # only "defence"/"security" in common — both broad field words
    assert not ed.has_concrete_subject_overlap(
        art, [{"title": "Indian Approach to Navigate China's Rise", "keywords": ["china", "defence", "security"]}]
    )


def test_specific_entity_is_subject_overlap():
    art = _article("Defence & Military", "Makkah Pact: Saudi-Pakistan defence agreement signed")
    assert ed.has_concrete_subject_overlap(
        art, [{"title": "The Makkah Declaration and Gulf security", "keywords": ["makkah", "saudi"]}]
    )


# --------------------------------------------------------------------------- #
# The exact W33 forced matches are now rejected                                #
# --------------------------------------------------------------------------- #


def test_makkah_pact_to_china_paper_rejected():
    a = _assess(_article("Defence & Military", "A new security triangle emerges with the Makkah Pact"),
                0.56, 0.9, "20251030-china-new-military-forces.pdf", ["Defence & Military"],
                ["china", "military", "forces"])
    assert a.bucket == ed.BUCKET_IGNORE
    assert "generic topic overlap" in (a.rejection_reason or "").lower()


def test_history_sheeter_to_war_response_rejected():
    a = _assess(_article("Governance & Institutions",
                         "History-sheeter Arjun Ayanki remanded, shifted to Thalassery jail"),
                0.70, 0.8, "Indias-Response-War-150526.pdf", ["Defence & Military"],
                ["war", "response", "military"])
    assert a.bucket == ed.BUCKET_IGNORE


def test_census_to_delimitation_rejected_or_not_strong():
    a = _assess(_article("Governance & Institutions",
                         "Census 2027: Ladakh to lead independent India's first caste enumeration"),
                0.67, 0.9, "Delimitation in J&K: A Constitutional Exercise", ["Governance & Institutions"],
                ["delimitation", "constituencies"])
    # census/caste vs delimitation share no specific subject -> rejected; and never Strong
    assert a.bucket != ed.BUCKET_STRONG


def test_generic_defence_story_not_strong_below_research_floor():
    """A 0.60 research match (topical neighbour) can no longer be Strong even in a central
    theme with a specific shared word."""
    a = _assess(_article("Defence & Military", "India tests new missile in defence trial exercise"),
                0.60, 0.9, "India missile defence programme review", ["Defence & Military"],
                ["missile"])
    assert a.bucket != ed.BUCKET_STRONG  # 0.60 < 0.70 strong-research floor


def test_strong_needs_high_research_match():
    """>= 0.70 research match + specific overlap + central mission -> Strong."""
    a = _assess(_article("China Studies", "China conducts military exercises near Taiwan Strait",
                         summary="taiwan"),
                0.80, 0.9, "China's Military Exercises around Taiwan", ["China Studies"],
                ["taiwan", "exercises"])
    assert a.bucket == ed.BUCKET_STRONG


# --------------------------------------------------------------------------- #
# Angle names the specific subject                                             #
# --------------------------------------------------------------------------- #


def test_angle_names_shared_subject():
    a = _assess(_article("China Studies", "China conducts military exercises near Taiwan Strait",
                         summary="taiwan"),
                0.80, 0.9, "China's Military Exercises around Taiwan", ["China Studies"],
                ["taiwan", "exercises"])
    assert "taiwan" in (a.editorial_angle or "").lower()


# --------------------------------------------------------------------------- #
# Dashboard planner is current-week only                                        #
# --------------------------------------------------------------------------- #


def test_planner_view_has_no_next_week_option():
    import inspect
    from dashboard.sections import planner_view
    src = inspect.getsource(planner_view.render)
    assert "Next week" not in src
    assert "timedelta(days=7)" not in src
