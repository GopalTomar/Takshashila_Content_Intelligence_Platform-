"""Round-4 regressions — the false positives still present in the 10-Aug W33 (v20) PDF.

Root cause: a single shared token that is not really the subject — a country the publication is
not actually about (Japan → fiscal paper), a broad activity noun (exercise, party, violence,
crime), or a month. Also pins the expert fix (no broad-theme fallback), junk "SlideDoc" titles,
and the human-readable reference titles.
"""
from database import db
from planner import editorial as ed

_ANALYTICS = {"themes": [], "summary": {}}


def _article(theme, headline, summary=""):
    return {"id": "n", "headline": headline, "summary": summary,
            "themes": db.dumps([theme] if isinstance(theme, str) else list(theme))}


def _assess(article, research_match, mission, pub_title, pub_themes, pub_keywords):
    policy = {"components": {"theme_fit": mission, "research_match": research_match,
                             "internal_depth": 1.0, "source_quality": 0.9, "recency": 1.0}}
    pubs = [{"title": pub_title, "themes": pub_themes, "keywords": pub_keywords,
             "rerank_score": research_match, "source_type": "pdf"}]
    return ed.editorial_assessment(article, policy, pubs, _ANALYTICS,
                                   has_publication_evidence=True, research_docs=pubs)


# ---- incidental country name is not a subject -------------------------------- #


def test_japan_reforms_to_fiscal_paper_rejected():
    """Japan's imperial reforms vs a fiscal-consolidation paper that merely mentions Japan in its
    keywords — the paper's title is not about Japan, so it is not a subject match."""
    a = _assess(_article("Indo-Pacific", "Japan's imperial reforms leave it out of step with other monarchies"),
                0.74, 0.9, "TDD-FiscalConsolidationKeytoGrowth-MVN-July2014", ["Indo-Pacific"],
                ["japan", "fiscal", "consolidation"])
    assert a.bucket == ed.BUCKET_IGNORE
    assert "generic topic overlap" in (a.rejection_reason or "").lower()


def test_country_in_publication_title_still_matches():
    """When the publication title IS about the country (Iran-War paper), the country match counts."""
    a = _assess(_article(["West Asia", "United States"], "Trump signals shift away from new Iran strikes"),
                0.72, 0.6, "Congress-Iran-War-20052026.pdf", ["West Asia"], ["iran", "war"])
    assert a.bucket != ed.BUCKET_IGNORE  # Iran is in the title — a real subject match


# ---- broad activity nouns are not a subject ---------------------------------- #


def test_naval_exercise_to_china_exercises_rejected():
    a = _assess(_article("China Studies", "India, U.S. navies to hold EOD exercise in Kochi from August 10"),
                0.68, 0.3, "20260105-China-Military-Exercises.pdf", ["China Studies"],
                ["china", "military", "exercises"])
    assert a.bucket == ed.BUCKET_IGNORE


def test_criminal_law_to_policing_rejected():
    a = _assess(_article("Governance & Institutions", "Why distance from crime scene matters in criminal law"),
                0.72, 0.8, "Network for Advanced Study of Law Enforcement and Policing",
                ["Governance & Institutions"], ["police", "policing"])
    assert a.bucket == ed.BUCKET_IGNORE


def test_violence_word_alone_not_a_match():
    a = _assess(_article("Governance & Institutions",
                         "Adivasi-Dalit convention seeks justice for Jogi, Muthanga violence victims"),
                0.66, 0.8, "TDD-Mobilised-Violence-MC-AP-DJ-2018-03.pdf", ["Governance & Institutions"],
                ["violence", "mobilisation"])
    assert a.bucket == ed.BUCKET_IGNORE


def test_month_name_is_not_a_subject():
    toks = ed._subject_tokens("meeting held in August")
    assert "august" not in toks and "meeting" not in toks  # month + broad noun excluded


# ---- junk 'SlideDoc' titles --------------------------------------------------- #


def test_slidedoc_is_junk():
    assert ed.is_junk_title("Manoj SlideDoc")
    assert ed.is_junk_title("Anushka book 3 Sets.cdr")


# ---- expert only from cited author ------------------------------------------- #


def test_expert_unassigned_without_author():
    expert, reason = ed.infer_expert_with_reason(
        [{"title": "Some Paper", "author": None, "themes": ["China Studies"]}], ["China Studies"], "China Studies")
    assert expert.startswith("Unassigned")


def test_expert_from_cited_author():
    expert, reason = ed.infer_expert_with_reason(
        [{"title": "Some Paper", "author": "Manoj Kewalramani", "themes": ["China Studies"]}],
        ["China Studies"], "China Studies")
    assert expert == "Manoj Kewalramani"


# ---- readable reference titles ----------------------------------------------- #


def test_readable_title_prettifies_filenames():
    assert ed.readable_title("Indian-Approach-to-Navigate-China-Rise.pdf") == "Indian Approach To Navigate China Rise"
    assert "Fiscal Consolidation" in ed.readable_title("TDD-FiscalConsolidationKeytoGrowth-MVN-July2014.pdf")
    # A already-readable title is returned unchanged.
    assert ed.readable_title("Rebooting AI in India") == "Rebooting AI in India"
