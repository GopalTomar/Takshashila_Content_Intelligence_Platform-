"""Coverage gaps: what the wider conversation is discussing that Takshashila is not.

This is the institution-facing view of the multi-source intelligence: across every source
the platform ingests — news, think tanks, research, government, code releases — which topics
are live outside but thin or absent inside the knowledge base, ranked by how much closing
the gap would serve the mission.
"""
from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st

from config.mission import MISSION
from dashboard import components as ui
from dashboard.theme import apply_chart_style, page_header
from database import db
from news.gap_analysis import analyse_gaps
from utils.text import fix_mojibake

BAND_COLOUR = {
    "Priority gap": "#8a2f2f",
    "Under-covered": "#b8730a",
    "Stale": "#8a6d1f",
    "Covered": "#1f7a44",
}


def _problem_statement(coverage) -> str:
    """One sharp sentence naming the problem, so the gap is unmistakable."""
    theme = fix_mojibake(coverage.theme)
    if coverage.band == "Priority gap":
        pct_ext = int(round(coverage.external_share * 100))
        pct_int = int(round(coverage.internal_share * 100))
        return (
            f"The wider conversation gives <strong>{theme}</strong> far more attention than Takshashila does "
            f"({pct_ext}% of external items vs {pct_int}% of our coverage; {coverage.external_items} external items, "
            f"{coverage.internal_documents} internal document(s)) — a central topic we are under-representing."
        )
    if coverage.band == "Under-covered":
        return (
            f"External interest in <strong>{theme}</strong> outpaces Takshashila's coverage "
            f"({coverage.external_items} external items vs {coverage.internal_documents} internal document(s)) — "
            f"the institution is under-represented on a topic that matters to it."
        )
    if coverage.band == "Stale":
        return (
            f"Takshashila's work on <strong>{theme}</strong> has gone quiet "
            f"(no research in ~18 months) while external interest continues — the position risks going out of date."
        )
    return (
        f"Coverage of <strong>{theme}</strong> is broadly proportionate "
        f"({coverage.internal_documents} internal vs {coverage.external_items} external) — no pressing gap."
    )


def render() -> None:
    page_header(
        "Coverage Gaps",
        "Mission-weighted gap analysis across every source",
        "Where external interest is high and Takshashila's own research is thin — ranked by how much the "
        "gap matters to the institution's agenda. Every figure is from stored data; the 'why' is grounded "
        "in the mission, not asserted.",
    )

    if int(db.scalar("SELECT COUNT(*) FROM news_articles")) == 0:
        ui.empty_state(
            "No ingested items to analyse yet.",
            "Refresh sources from Current News, then run 'Correlate news'.",
        )
        return

    ui.panel("Mission", MISSION["summary"], eyebrow_text="The agenda this analysis is weighted against")

    min_external = st.slider("Minimum external items for a theme to be considered", 1, 8, 2)
    gaps = analyse_gaps(min_external=min_external)
    if not gaps:
        ui.empty_state("No theme met the threshold. Ingest more sources or lower the minimum.")
        return

    bands: dict = {}
    for coverage in gaps:
        bands[coverage.band] = bands.get(coverage.band, 0) + 1
    ui.kpi_row(
        [
            {"label": "Priority gaps", "value": bands.get("Priority gap", 0), "context": "central, active, absent"},
            {"label": "Under-covered", "value": bands.get("Under-covered", 0), "context": "thin against external interest"},
            {"label": "Stale", "value": bands.get("Stale", 0), "context": "covered once, not recently"},
            {"label": "Covered", "value": bands.get("Covered", 0), "context": "broadly proportionate"},
        ]
    )
    st.markdown(
        "**How to read these bands.** Each theme is compared on its *share* of the external conversation versus "
        "its *share* of Takshashila's own coverage — shares, not raw counts, so the result holds regardless of how "
        "large the knowledge base is."
    )
    st.markdown(
        "- **Priority gap** — a mission-central theme that takes a much larger slice of the outside conversation "
        "than of our own output. Build on these first.\n"
        "- **Under-covered** — the outside world gives it more attention than we do, though less starkly.\n"
        "- **Stale** — we have written on it, but nothing in ~18 months while interest continues.\n"
        "- **Covered** — our coverage is broadly proportionate to external attention.\n\n"
        "If every theme is **Covered**, it means the knowledge base already covers the themes currently in the news "
        "at least as much as the outside conversation does — which, with a large indexed corpus, is common and is a "
        "healthy sign, not an error."
    )

    ui.rule()
    ui.eyebrow("External interest vs internal coverage")
    frame = pd.DataFrame(
        [
            {
                "Theme": coverage.theme,
                "External items": coverage.external_items,
                "Internal documents": coverage.internal_documents,
                "Mission priority": coverage.mission_priority,
                "Gap score": coverage.gap_score,
                "Band": coverage.band,
            }
            for coverage in gaps
        ]
    )
    figure = px.scatter(
        frame,
        x="Internal documents",
        y="External items",
        size="Mission priority",
        color="Band",
        hover_name="Theme",
        color_discrete_map=BAND_COLOUR,
        labels={"Internal documents": "Takshashila research documents", "External items": "External items ingested"},
    )
    st.plotly_chart(apply_chart_style(figure, height=380), width="stretch")
    st.caption(
        "Top-left — much external interest, little internal research — is where new work is most warranted. "
        "Larger points matter more to the mission."
    )

    ui.rule()
    ui.eyebrow("Ranked gaps — where to focus")
    for index, coverage in enumerate(gaps[:20], start=1):
        colour = BAND_COLOUR.get(coverage.band, "#6b6b6b")
        st.markdown(
            f"""
            <div class="tk-card" style="border-left:4px solid {colour}">
              <div style="display:flex;justify-content:space-between;align-items:baseline">
                <div style="font-family:Lora,serif;font-size:1.05rem;color:#620d3c;font-weight:600">
                  G.{index:02d} &nbsp; {fix_mojibake(coverage.theme)}
                </div>
                <div class="tk-muted">{coverage.band} · gap score {coverage.gap_score:.2f}</div>
              </div>
              <div style="margin-top:0.4rem"><strong style="color:{colour}">The problem:</strong> {_problem_statement(coverage)}</div>
              <div style="margin-top:0.3rem">{fix_mojibake(coverage.rationale)}</div>
              <div class="tk-muted" style="margin-top:0.35rem">
                External: {coverage.external_items} item(s) from {coverage.external_sources} source(s),
                {coverage.trusted_external} trusted &nbsp;·&nbsp;
                Internal: {coverage.internal_documents} document(s), {coverage.internal_recent} recent &nbsp;·&nbsp;
                Mission priority: {coverage.mission_priority}
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if coverage.example_sources:
            with st.expander(f"What's driving this externally ({len(coverage.example_sources)} example[s])", expanded=False):
                for example in coverage.example_sources:
                    title = fix_mojibake(example.get("headline") or "(untitled)")
                    if example.get("url"):
                        st.markdown(f"- [{title}]({example['url']}) · {example.get('source') or '—'} · {example.get('source_type') or ''}")
                    else:
                        st.markdown(f"- {title} · {example.get('source') or '—'}")
