"""Tests for the presentation and reasoning fixes in this round."""
import pytest

from database import db


# ---------------------------------------------------------- sanitise_text --
def test_sanitise_text_strips_html_and_mojibake():
    from utils.text import sanitise_text

    assert sanitise_text("#Thursdays where ideas are grilled</div>") == "#Thursdays where ideas are grilled"
    assert sanitise_text("Caf\u00c3\u00a9 &amp; policy").startswith("Caf")
    assert "&amp;" not in sanitise_text("A &amp; B")
    assert sanitise_text("<p>Hello</p> <span>world</span>") == "Hello world"
    assert sanitise_text("") == ""
    assert sanitise_text(None) == ""


# ------------------------------------------------------------ format_answer --
def test_format_answer_produces_lead_and_bullets():
    from rag.pipeline import format_answer

    messy = "The programme faces challenges.\n* It launched satellites [S3]\n1. Reforms introduced [S4]"
    out = format_answer(messy)
    assert out.startswith("**")            # bold lead line
    assert "- It launched satellites [S3]" in out
    assert "- Reforms introduced [S4]" in out


def test_format_answer_strips_heading_and_quote():
    from rag.pipeline import format_answer

    out = format_answer("### Heading\nSome answer text")
    assert not out.startswith("#")
    out2 = format_answer("> quoted lead\n- point")
    assert not out2.startswith(">")


def test_format_answer_empty():
    from rag.pipeline import format_answer

    assert format_answer("") == ""


# ------------------------------------------------------- policy-fit explain --
@pytest.fixture()
def seeded(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "ui.sqlite3")
    db.close_connection()
    db.init_db(tmp_path / "ui.sqlite3")
    db.upsert("documents", {
        "uuid": "doc::space", "source_type": "pdf", "url": "https://takshashila.org.in/space.pdf",
        "title": "Human Spaceflight: Indian Goals", "body": "India space policy and human spaceflight. " * 40,
        "themes": db.dumps(["Space"]), "content_type": "Publication", "created_at": "2026-06-01T00:00:00+05:30",
    }, conflict_key="uuid")
    from knowledge_base.builder import build_embeddings, rebuild_chunks
    rebuild_chunks()
    build_embeddings(force=True, provider="hashing")
    yield
    db.close_connection()


def test_explain_policy_fit_returns_comparison(seeded):
    from news.correlate import correlate_article, explain_policy_fit

    article = {
        "id": "n-space", "headline": "ISRO announces new human spaceflight milestone",
        "summary": "India's space programme reaches a milestone.",
        "url": "https://www.thehindu.com/space.ece", "source": "thehindu.com",
        "published_at": "2026-07-25T10:00:00+05:30", "themes": db.dumps(["Space"]),
    }
    db.upsert("news_articles", {**article}, conflict_key="id")
    correlate_article(article, persist=True)

    explanation = explain_policy_fit("n-space")
    assert explanation["band"] in ("Strong candidate", "Worth considering", "Monitor", "Not a fit")
    assert "components" in explanation and "internal_depth" in explanation["components"]
    assert "comparison" in explanation and explanation["comparison"]
    # There is internal Space research, so the comparison should reference existing work.
    assert explanation["internal_documents"]


def test_explain_policy_fit_unknown_article(seeded):
    from news.correlate import explain_policy_fit

    assert explain_policy_fit("does-not-exist") == {}


# ----------------------------------------------------------- checklist why --
def test_checklist_items_carry_a_reason(seeded):
    from planner.checklist import generate_checklist

    # Seed an event today so the calendar branch fires with a reason.
    from utils.dates import now_local
    today = now_local().date().isoformat()
    db.upsert("events", {
        "id": "ev-1", "title": "Public webinar on space policy", "start_at": f"{today}T15:00:00+05:30",
        "audience": "External", "event_type": "Public Event", "themes": db.dumps(["Space"]),
    }, conflict_key="id")

    items = generate_checklist()
    calendar_items = [i for i in items if i["category"] == "Calendar"]
    assert calendar_items, "expected a calendar checklist item"
    assert calendar_items[0].get("reason"), "calendar item should carry a reason"
    assert "audience" in calendar_items[0]["reason"].lower()


# -------------------------------------------------------------- PDF + logo --
def test_roadmap_pdf_embeds_logo_when_present():
    from planner.roadmap_pdf import build_roadmap_pdf

    plan = {
        "week": "2026-W31", "week_start": "2026-07-27", "week_end": "2026-08-02",
        "generated_at": "2026-07-27T12:00:00+05:30",
        "inputs": {"events_considered": 5, "correlated_articles": 12, "knowledge_base_documents": 2158},
        "days": [
            {"day": "Monday", "date": "2026-07-27", "items": [
                {"topic": "Artemis explained", "content_type": "Thread", "audience": "Policy",
                 "priority": "Critical", "reason": "Strong candidate.", "suggested_author": "Arjun Gargeyas",
                 "estimated_impact": "median 724 impressions",
                 "evidence": [{"title": "src", "url": "https://x.com/a"}]}
            ], "note": None},
        ],
    }
    pdf = build_roadmap_pdf(plan)
    assert pdf.startswith(b"%PDF")
    # With the logo image embedded the PDF is substantially larger than a text-only one.
    assert len(pdf) > 20000


# --------------------------------------------------- RAG LLMResponse fix ----
def test_answer_question_handles_llmresponse(seeded, monkeypatch):
    """Regression: format_answer must receive response.text (a str), never the LLMResponse
    object, or the section crashes with 'argument of type LLMResponse is not iterable'."""
    from llm import groq_client
    from rag import pipeline

    class FakeResponse:
        text = "Takshashila has published on this.\n* Point one [S1]\n* Point two [S2]"
        model = "test-model"

    monkeypatch.setattr(groq_client, "available", lambda: True)
    monkeypatch.setattr(groq_client, "complete", lambda *a, **k: FakeResponse())

    result = pipeline.answer_question("space policy", style="standard")
    assert result.answer.startswith("**")           # formatted, no crash
    assert "- Point one [S1]" in result.answer
    assert result.model == "test-model"


# ------------------------------------------- coded_item HTML not a codeblock --
def test_coded_item_emits_unindented_html():
    """The card HTML must have no leading indentation, or Streamlit renders it as a code
    block and shows raw <div> tags (the bug seen in Universal Search / crawled pages)."""
    import dashboard.components as components

    captured = {}
    import streamlit as st

    original = st.markdown
    st.markdown = lambda html_text, **kw: captured.setdefault("html", html_text)
    try:
        components.coded_item("P.01", "A page title", meta="meta", url="https://example.com/x")
    finally:
        st.markdown = original

    html_text = captured.get("html", "")
    assert html_text.startswith("<div"), "card HTML should start with a tag, no indentation"
    assert "\n    " not in html_text, "card HTML must not contain indented lines"


# ------------------------------------------- semantic policy comparison -----
def test_explain_policy_fit_uses_semantic_matches(seeded):
    """The comparison must show documents matched to the article's content, not any document
    that merely shares a theme label."""
    from news.correlate import correlate_article, explain_policy_fit

    # A clearly-Space article; the seeded fixture has a Space publication.
    article = {
        "id": "n-space2", "headline": "ISRO plans crewed orbital mission",
        "summary": "India human spaceflight programme milestone with Gaganyaan.",
        "url": "https://www.thehindu.com/isro.ece", "source": "thehindu.com",
        "published_at": "2026-07-25T10:00:00+05:30", "themes": db.dumps(["Space"]),
    }
    db.upsert("news_articles", {**article}, conflict_key="id")
    correlate_article(article, persist=True)

    explanation = explain_policy_fit("n-space2")
    # Every returned internal document carries a real content-match score.
    for document in explanation["internal_documents"]:
        assert "score" in document
    assert "match this article by content" in explanation["comparison"] or "open new ground" in explanation["comparison"]


# ------------------------------------------------ context noise cleaning ----
def test_clean_context_text_strips_toc_noise():
    from rag.pipeline import clean_context_text

    assert "2.2.2.2" not in clean_context_text("Orbital Dangers 2.2.2.2.2.2.2.2.2.2 flight")
    assert clean_context_text("Intro ........... 38 Space ......... 42") == "Intro 38 Space 42"
    assert clean_context_text("") == ""


def test_format_answer_guards_degenerate_output():
    from rag.pipeline import format_answer

    guarded = format_answer("2." * 300)
    assert "unusable" in guarded.lower()
    # A normal answer is untouched.
    good = format_answer("Takshashila published on ISRO.\n* Point [S1]")
    assert good.startswith("**") and "[S1]" in good


# --------------------------------------------- share-based gap banding ------
def test_gap_analysis_uses_shares_not_raw_counts(seeded):
    """A theme that is a large share of external attention but a tiny share of internal
    coverage must surface as a gap even when the corpus is large."""
    import hashlib

    from news.gap_analysis import analyse_gaps

    # Large internal corpus dominated by one theme; a central theme barely covered.
    for i in range(200):
        db.upsert("documents", {"uuid": f"big::{i}", "source_type": "pdf", "title": f"Econ {i}",
                                "body": "economic policy " * 20, "themes": db.dumps(["Economic Policy"]),
                                "created_at": "2026-01-01T00:00:00+05:30"}, conflict_key="uuid")
    db.upsert("documents", {"uuid": "semi::1", "source_type": "pdf", "title": "Chips",
                            "body": "semiconductor " * 20, "themes": db.dumps(["Semiconductors"]),
                            "created_at": "2026-01-01T00:00:00+05:30"}, conflict_key="uuid")
    # External: Semiconductors hot, Economic Policy quiet.
    for theme, n in [("Semiconductors", 12), ("Economic Policy", 2)]:
        for i in range(n):
            aid = hashlib.sha1(f"{theme}-{i}".encode()).hexdigest()[:16]
            db.upsert("news_articles", {"id": aid, "url": f"https://thehindu.com/{theme}-{i}",
                                        "headline": f"{theme} {i}", "summary": theme, "body": theme,
                                        "source": "thehindu.com", "source_type": "news", "trust_tier": "established",
                                        "published_at": "2026-07-25T10:00:00+05:30", "themes": db.dumps([theme]),
                                        "content_hash": aid}, conflict_key="id")

    gaps = {g.theme: g for g in analyse_gaps(min_external=2)}
    assert "Semiconductors" in gaps
    # Semiconductors: big external share, tiny internal share -> a gap, not "Covered".
    assert gaps["Semiconductors"].band in ("Priority gap", "Under-covered")
    assert gaps["Semiconductors"].external_share > gaps["Semiconductors"].internal_share


# ------------------------------------------- planner rewrite guardrail ------
def test_planner_rewrite_rejects_vague_and_keeps_specifics():
    from planner.weekly_planner import _accept_rewrite

    # Vague rewrite that drops the action prefix -> keep the original.
    original = "Promote: [Research++] Brainstorming India's leverage options against China"
    assert _accept_rewrite(original, "India's leverage options against China") == original
    # Vague reason -> keep the original detailed reason.
    reason = "Research Meeting on 29 Jul 2026, 09:30 with 4 invitees recorded in the calendar."
    assert _accept_rewrite(reason, "Upcoming research meeting") == reason
    # A genuine improvement that keeps the prefix -> accept it.
    assert _accept_rewrite("Explainer: Anil Menon Launches to Space Station",
                           "Explainer: Anil Menon launches to the ISS") == "Explainer: Anil Menon launches to the ISS"
    # Empty rewrite -> keep original.
    assert _accept_rewrite("Recap: China workshop", "") == "Recap: China workshop"


# ------------------------------------------- RAG citation pruning -----------
def test_prune_citations_keeps_only_cited_sources():
    from rag.pipeline import _prune_citations

    text = "**Answer.**\n- Point one [S1]\n- Point two [S4]"
    citations = [{"title": f"doc{i}", "marker": f"S{i}"} for i in range(1, 6)]
    contexts = [f"ctx{i}" for i in range(1, 6)]
    new_text, new_cites, new_ctx = _prune_citations(text, citations, contexts)
    assert [c["title"] for c in new_cites] == ["doc1", "doc4"]
    assert "[S1]" in new_text and "[S2]" in new_text and "[S4]" not in new_text
    assert new_ctx == ["ctx1", "ctx4"]


def test_prune_citations_handles_no_markers():
    from rag.pipeline import _prune_citations

    text = "**A plain answer with no markers.**"
    citations = [{"title": f"doc{i}", "marker": f"S{i}"} for i in range(1, 6)]
    new_text, new_cites, _ = _prune_citations(text, citations, citations)
    # Falls back to a small number of supporting sources, not all five.
    assert 1 <= len(new_cites) <= 3


# --------------------------------------- section-number leak (image 3/4) ----
def test_format_answer_catches_section_number_outline():
    from rag.pipeline import format_answer

    # A regurgitated numbered outline like "1.1.2 ... 1.1.3 ... 1.1.56".
    wall = "flight, deep space exploration. " + " ".join(
        f"1.1.{i}. Space Item The government should promote space policy." for i in range(2, 56)
    )
    result = format_answer(wall)
    assert "unusable" in result.lower()


def test_clean_context_strips_section_numbers_keeps_years():
    from rag.pipeline import clean_context_text

    cleaned = clean_context_text("1.1.2. Restructuring of ISRO is essential. Published in 2024.")
    assert "1.1.2" not in cleaned
    assert "2024" in cleaned  # a bare year is not a section number
    assert "ISRO" in cleaned


def test_normal_answer_with_numbers_survives():
    from rag.pipeline import format_answer

    good = "Takshashila published in 2024 on ISRO.\n- Orbital dangers [S1]\n- Space reforms [S2]"
    out = format_answer(good)
    assert "2024" in out and "[S1]" in out and out.startswith("**")


# --------------------------------------------- checklist PDF export ---------
def test_checklist_pdf_builds_with_evidence():
    from planner.checklist_pdf import build_checklist_pdf
    from database import db

    items = [
        {"text": "Thread: Cauvery water issue", "category": "Content plan", "priority": "Critical",
         "status": "Pending", "reason": "Policy issue", "notes": "",
         "evidence": db.dumps([{"title": "Cauvery news", "url": "https://x.com/a", "type": "news"}])},
        {"text": "Prepare promotion for AI meeting", "category": "Priority engine", "priority": "Critical",
         "status": "Done", "reason": "Public Event in 1 day.", "notes": "assigned",
         "evidence": db.dumps([])},
    ]
    pdf = build_checklist_pdf(items, "2026-07-30")
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 3000


def test_checklist_pdf_handles_empty_day():
    from planner.checklist_pdf import build_checklist_pdf

    pdf = build_checklist_pdf([], "2026-07-30")
    assert pdf.startswith(b"%PDF")
