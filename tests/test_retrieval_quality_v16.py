"""Tests for v16 retrieval-quality improvements: topic compatibility, PDF/website dedup,
junk-title handling, and source-priority weighting."""
from database import db
from planner import editorial as ed
from rag.retriever import source_weight


# --------------------------------------------------------------------------- #
# Topic compatibility — the core W33 fix                                       #
# --------------------------------------------------------------------------- #


def test_shared_theme_alone_is_not_enough():
    """The exact W33 false match: a disaster story and a trade-blocs paper share the coarse
    theme 'Economic Policy' but nothing else — must be rejected."""
    disaster = {"headline": "Kerala govt begins long-term disaster resilience programme",
                "summary": "flood disaster resilience", "themes": db.dumps(["Economic Policy"])}
    blocs = {"title": "Sectoral Plurilateral Blocs", "themes": ["Economic Policy"],
             "keywords": ["plurilateral", "blocs", "trade", "coercion"], "rerank_score": 0.3}
    assert ed.publication_is_relevant(disaster, blocs) is False


def test_same_theme_and_shared_subject_is_relevant():
    semi = {"headline": "India tightens semiconductor export controls", "summary": "chip policy",
            "themes": db.dumps(["Semiconductors"])}
    pub = {"title": "India Semiconductor Ecosystem", "themes": ["Semiconductors"],
           "keywords": ["semiconductor", "fabs"], "rerank_score": 0.3}
    assert ed.publication_is_relevant(semi, pub) is True


def test_strong_overlap_bridges_a_mislabelled_theme():
    """A mislabelled news theme should not block a genuinely on-subject paper when there is
    strong concrete overlap (disaster+resilience) across theme labels."""
    disaster = {"headline": "Kerala begins long-term disaster resilience programme",
                "summary": "disaster resilience", "themes": db.dumps(["Economic Policy"])}
    water = {"title": "Kaveri Dynamic Water Management", "themes": ["Climate & Energy"],
             "keywords": ["water", "disaster", "resilience", "flood"], "rerank_score": 0.3}
    assert ed.publication_is_relevant(disaster, water) is True


# --------------------------------------------------------------------------- #
# Dedup & junk titles                                                          #
# --------------------------------------------------------------------------- #


def test_pdf_and_website_twins_collapse_to_one_pdf():
    pubs = [
        {"title": "A Report", "url": "https://x/20260125-sectoral-blocs.html", "rerank_score": 0.6},
        {"title": "20260125-sectoral-blocs.pdf", "url": "https://x/assets/20260125-sectoral-blocs.pdf", "rerank_score": 0.5},
    ]
    out = ed.dedupe_publications(pubs)
    assert len(out) == 1 and out[0]["url"].endswith(".pdf")


def test_junk_titles_detected():
    assert ed.is_junk_title("PowerPoint Presentation")
    assert ed.is_junk_title("Microsoft Word - draft.docx")
    assert ed.is_junk_title("")
    assert not ed.is_junk_title("India-Semiconductor-Ecosystem-TDS.pdf")


# --------------------------------------------------------------------------- #
# Source-priority weighting                                                    #
# --------------------------------------------------------------------------- #


def test_source_weight_orders_research_above_linkedin_and_calendar():
    assert source_weight("pdf", "Policy Brief") == 1.0
    assert source_weight("pdf", None) == 1.0
    assert source_weight("website", "Publication") > source_weight("website", "Blog")
    assert source_weight("website", "Blog") > source_weight("linkedin", None)
    assert source_weight("linkedin", None) > source_weight("calendar", None)
    assert source_weight("calendar", None) == 0.30


def test_pdf_never_scored_below_its_content_tier():
    # A PDF classified only as a generic blog should still get the PDF artefact weight.
    assert source_weight("pdf", "Blog") == 1.0
