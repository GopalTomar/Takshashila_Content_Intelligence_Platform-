"""RAG search: grounded question answering over the knowledge base."""
from __future__ import annotations

import html as html_lib

import streamlit as st

from config.settings import settings
from dashboard import components as ui
from dashboard.theme import page_header
from database import db
from llm import groq_client
from rag.pipeline import NO_EVIDENCE, answer_question
from utils.dates import humanise

EXAMPLES = [
    "Which research has Takshashila published on AI governance?",
    "Which experts focus on China?",
    "Which podcast relates to semiconductors?",
    "What publications are related to water policy?",
    "Show all work linked to geospatial.",
    "Find every publication mentioning ISRO.",
]

STYLES = {"Short": "short", "Standard": "standard", "Detailed": "detailed"}


def _source_link(citation: dict) -> str:
    url = citation.get("url")
    title = citation.get("title") or "(untitled)"
    if url:
        safe = html_lib.escape(url, quote=True)
        return f"<a href='{safe}' target='_blank' rel='noopener'>{html_lib.escape(title)}</a>"
    return html_lib.escape(title)


def render() -> None:
    page_header(
        "RAG Search",
        "Grounded question answering",
        "Answers are drawn only from indexed material. Where the evidence is absent, the platform says so.",
    )

    if not groq_client.available():
        ui.data_quality_note(
            "No Groq API key is configured, so answers are returned as retrieved passages without synthesis. "
            "Set GROQ_API_KEY in .env to enable generated answers."
        )

    question = st.text_input("Question", placeholder="Which research has Takshashila published on AI governance?")
    chips = st.columns(3)
    for index, example in enumerate(EXAMPLES):
        with chips[index % 3]:
            if st.button(example, key=f"example_{index}"):
                st.session_state["rag_question"] = example
                question = example

    question = question or st.session_state.get("rag_question", "")

    controls = st.columns([2, 2, 2])
    with controls[0]:
        style_label = st.radio("Response length", list(STYLES.keys()), index=1, horizontal=True)
    with controls[1]:
        top_k = st.slider("Passages to consider", 3, 20, settings.retrieval_top_k)
    with controls[2]:
        model = st.selectbox("Model", groq_client.list_models()) if groq_client.available() else None

    with st.expander("Filters", expanded=False):
        columns = st.columns(3)
        with columns[0]:
            sources = st.multiselect(
                "Source type",
                [row["source_type"] for row in db.query("SELECT DISTINCT source_type FROM documents ORDER BY source_type")],
            )
        with columns[1]:
            programmes = st.multiselect(
                "Programme",
                [row["programme"] for row in db.query("SELECT DISTINCT programme FROM documents WHERE programme IS NOT NULL ORDER BY programme")],
            )
        with columns[2]:
            content_types = st.multiselect(
                "Content type",
                [row["content_type"] for row in db.query("SELECT DISTINCT content_type FROM documents WHERE content_type IS NOT NULL ORDER BY content_type")],
            )

    if not question:
        ui.empty_state("Ask a question of the knowledge base.", "Use a chip above or type your own.")
        return

    filters = {}
    if sources:
        filters["source_types"] = sources
    if programmes:
        filters["programmes"] = programmes
    if content_types:
        filters["content_types"] = content_types

    with st.spinner("Retrieving evidence…"):
        result = answer_question(
            question,
            filters=filters or None,
            top_k=top_k,
            model=model,
            style=STYLES[style_label],
        )

    ui.eyebrow(f"Answer · {result.engine}" + (f" · {result.model}" if result.model else ""))
    if result.answer.strip() == NO_EVIDENCE:
        st.warning(NO_EVIDENCE)
        st.caption(
            "Nothing in the index clears the evidence threshold for this question. "
            "Crawling more of the website or widening the filters may change that."
        )
        return

    st.markdown(result.answer)

    ui.rule()
    ui.eyebrow(f"Citations · {len(result.citations)} source(s)")
    st.caption("Every bracketed marker in the answer maps to a source below. Titles link to the original where a URL exists.")
    for index, citation in enumerate(result.citations, start=1):
        context = result.contexts[index - 1] if index - 1 < len(result.contexts) else None
        header = f"[S{index}] · {citation['source_type']} · score {citation['score']}"
        with st.expander(header, expanded=index <= 3):
            st.markdown(f"**{_source_link(citation)}**", unsafe_allow_html=True)
            ui.definition_table(
                [
                    ("Author", citation.get("author") or "—"),
                    ("Created", humanise(citation.get("created_at"), "%d %b %Y") if citation.get("created_at") else "—"),
                    ("Term coverage", citation.get("term_coverage")),
                    ("Cosine", citation.get("cosine")),
                    ("BM25", citation.get("bm25")),
                    ("Source URL", citation.get("url") or "—"),
                ]
            )
            if context is not None:
                st.markdown(f"<div class='tk-muted'>{html_lib.escape(context.text[:1500])}</div>", unsafe_allow_html=True)
