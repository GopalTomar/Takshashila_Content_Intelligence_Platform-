"""Knowledge base: what has been indexed, from where, and in what shape."""
from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard import components as ui
from dashboard.theme import apply_chart_style, page_header
from database import db
from utils.text import fix_mojibake
from knowledge_base.builder import build_embeddings, export_knowledge_base, kb_status, rebuild_chunks
from utils.dates import humanise


def render() -> None:
    page_header(
        "Knowledge Base",
        "Documents · chunks · embeddings",
        "Each document keeps its source URL, crawl date and chunk identifiers, so any answer can be traced back.",
    )

    status = kb_status()
    ui.kpi_row(
        [
            {"label": "Documents", "value": f"{status['documents']:,}", "context": " · ".join(f"{k}: {v}" for k, v in status["by_source"].items()) or "—"},
            {"label": "Chunks", "value": f"{status['chunks']:,}", "context": "structure-aware splitting"},
            {"label": "Vectors", "value": f"{status['vectors']:,}", "context": f"{status['vector_backend']} back-end"},
            {"label": "Embedding model", "value": status["embedding_model"] or "not built", "context": humanise(status["last_build"], "%d %b %Y, %H:%M")},
        ]
    )

    if status["degraded_embeddings"]:
        ui.data_quality_note(
            "Embeddings were built with the hashing fallback, which is lexical rather than semantic. "
            "Install sentence-transformers and rebuild for full retrieval quality."
        )

    ui.rule()
    left, right = st.columns([1, 1], gap="large")
    with left:
        ui.eyebrow("Documents by source")
        if status["by_source"]:
            frame = pd.DataFrame(sorted(status["by_source"].items()), columns=["source", "documents"])
            figure = px.bar(frame, x="source", y="documents", labels={"source": "", "documents": "Documents"})
            st.plotly_chart(apply_chart_style(figure, height=280, legend=False), width="stretch")
    with right:
        ui.eyebrow("Themes across the base")
        counts: dict[str, int] = {}
        for row in db.query("SELECT themes FROM documents"):
            for theme in db.loads(row["themes"], []):
                counts[theme] = counts.get(theme, 0) + 1
        if counts:
            frame = pd.DataFrame(sorted(counts.items(), key=lambda item: -item[1])[:15], columns=["theme", "documents"])
            figure = px.bar(frame, x="documents", y="theme", orientation="h", labels={"documents": "Documents", "theme": ""})
            st.plotly_chart(apply_chart_style(figure, height=280, legend=False), width="stretch")
        else:
            ui.empty_state("No themes detected yet.")

    ui.rule()
    ui.eyebrow("Website material by content type")
    st.caption(
        "How many of each kind of page the crawler classified — publications, blogs, podcasts, books, courses and "
        "so on — from the URL and page structure. This is the breakdown of what was actually indexed."
    )
    typed = db.rows_to_dicts(
        db.query(
            """SELECT COALESCE(content_type, 'Unclassified') AS content_type, COUNT(*) AS documents
               FROM documents WHERE source_type IN ('website','pdf')
               GROUP BY content_type ORDER BY documents DESC"""
        )
    )
    if typed:
        figure = px.bar(pd.DataFrame(typed), x="documents", y="content_type", orientation="h",
                        labels={"documents": "Documents", "content_type": ""})
        st.plotly_chart(apply_chart_style(figure, height=260, legend=False), width="stretch")
    else:
        ui.empty_state(
            "No website material indexed yet.",
            "Run a crawl from Admin; publications, blogs, podcasts and PDFs are typed from their URLs.",
        )

    ui.rule()
    ui.eyebrow("Browse")
    filters = st.columns(3)
    with filters[0]:
        sources = st.multiselect("Source", sorted(status["by_source"].keys()))
    with filters[1]:
        from crawler.extractor import _looks_like_person

        author_rows = db.query(
            "SELECT DISTINCT author FROM documents WHERE author IS NOT NULL AND author != '' ORDER BY author"
        )
        clean_authors = [row["author"] for row in author_rows if _looks_like_person(row["author"])]
        authors = st.multiselect("Author", clean_authors)
    with filters[2]:
        text = st.text_input("Title or body contains", "")
    content_types = st.multiselect(
        "Content type",
        [row["content_type"] for row in db.query(
            "SELECT DISTINCT content_type FROM documents WHERE content_type IS NOT NULL ORDER BY content_type")],
    )

    clauses, params = [], []
    if sources:
        clauses.append(f"source_type IN ({','.join('?' for _ in sources)})")
        params.extend(sources)
    if authors:
        clauses.append(f"author IN ({','.join('?' for _ in authors)})")
        params.extend(authors)
    if content_types:
        clauses.append(f"content_type IN ({','.join('?' for _ in content_types)})")
        params.extend(content_types)
    if text:
        clauses.append("(title LIKE ? OR body LIKE ?)")
        params.extend([f"%{text}%", f"%{text}%"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = db.rows_to_dicts(
        db.query(f"SELECT * FROM documents {where} ORDER BY COALESCE(created_at, ingested_at) DESC LIMIT 200", params)
    )

    st.caption(f"{len(rows)} document(s) shown, newest first.")
    for index, document in enumerate(rows[:60], start=1):
        with st.expander(f"D.{index:03d}  {fix_mojibake(document['title'] or '(untitled)')}  ·  {document['source_type']}"):
            chunk_count = db.scalar("SELECT COUNT(*) FROM chunks WHERE doc_uuid = ?", (document["uuid"],))
            ui.definition_table(
                [
                    ("UUID", document["uuid"]),
                    ("Source", document["source_type"]),
                    ("URL", document["url"] or "—"),
                    ("Author", document["author"] or "—"),
                    ("Programme", document["programme"] or "—"),
                    ("Created", humanise(document["created_at"], "%d %b %Y")),
                    ("Ingested", humanise(document["ingested_at"], "%d %b %Y, %H:%M")),
                    ("Themes", ", ".join(db.loads(document["themes"], [])) or "—"),
                    ("Chunks", chunk_count),
                    ("Content hash", (document["content_hash"] or "—")[:16]),
                ]
            )
            if document.get("summary"):
                st.markdown(f"<div class='tk-muted'>{document['summary']}</div>", unsafe_allow_html=True)

    ui.rule()
    ui.eyebrow("Maintenance")
    actions = st.columns(3)
    with actions[0]:
        if st.button("Re-chunk documents →"):
            with st.spinner("Chunking…"):
                result = rebuild_chunks()
            st.success(f"{result['chunks']:,} chunks from {result['documents']:,} documents")
            st.rerun()
    with actions[1]:
        if st.button("Rebuild embeddings →"):
            with st.spinner("Embedding…"):
                result = build_embeddings(force=True)
            st.success(f"{result.get('vectors', 0):,} vectors with {result.get('model')}")
            st.rerun()
    with actions[2]:
        if st.button("Export knowledge base →"):
            with st.spinner("Writing exports…"):
                outputs = export_knowledge_base()
            st.success("Exported: " + ", ".join(f"{key}" for key in outputs))
            st.caption(" · ".join(outputs.values()))
