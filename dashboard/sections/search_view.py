"""Universal search across every store the platform holds."""
from __future__ import annotations

import streamlit as st

from dashboard import components as ui
from dashboard.theme import page_header
from database import db
from llm import groq_client
from rag.pipeline import NO_EVIDENCE, answer_question
from rag.retriever import Retriever
from utils.dates import humanise
from utils.text import fix_mojibake, snippet

STORES = ["Knowledge base", "Events", "LinkedIn posts", "News", "Crawled pages"]


def render() -> None:
    page_header(
        "Universal Search",
        "One query across every store",
        "Semantic and keyword search over documents, plus direct lookups in the calendar, posts, news and pages.",
    )

    query = st.text_input("Search", placeholder="ISRO, semiconductor, geospatial, defence reform…")
    columns = st.columns([2, 1, 1])
    with columns[0]:
        stores = st.multiselect("Search in", STORES, default=STORES)
    with columns[1]:
        limit = st.slider("Results per store", 3, 25, 8)
    with columns[2]:
        semantic = st.toggle("Semantic ranking", value=True)

    synthesise = st.toggle(
        "Also answer the query in prose (uses the knowledge base and the language model)",
        value=False,
        help="Draws a grounded, cited answer from indexed material — the same engine as RAG Search.",
    )

    if not query.strip():
        ui.empty_state("Enter a term to search everything the platform holds.")
        return

    if synthesise:
        with st.spinner("Composing a grounded answer…"):
            answer = answer_question(query, top_k=max(8, limit), style="standard")
        ui.eyebrow("Answer" + (f" · {answer.engine}" if answer.grounded else ""))
        if answer.answer.strip() == NO_EVIDENCE:
            st.warning(NO_EVIDENCE)
        else:
            st.markdown(answer.answer)
            with st.expander(f"Sources for this answer ({len(answer.citations)})", expanded=False):
                for index, citation in enumerate(answer.citations, start=1):
                    title = fix_mojibake(citation.get("title") or "(untitled)")
                    if citation.get("url"):
                        st.markdown(f"**[S{index}]** [{title}]({citation['url']}) · {citation['source_type']}")
                    else:
                        st.markdown(f"**[S{index}]** {title} · {citation['source_type']}")
        ui.rule()

    like = f"%{query}%"

    def _doc_url(uuid: str):
        row = db.query_one("SELECT url FROM documents WHERE uuid = ?", (uuid,))
        return row["url"] if row else None

    if "Knowledge base" in stores:
        ui.eyebrow("Knowledge base")
        if semantic:
            results = Retriever().retrieve(query, top_k=limit)
            if not results:
                ui.empty_state("No passage matched.")
            for index, item in enumerate(results, start=1):
                ui.coded_item(
                    code=f"K.{index:02d}",
                    title=fix_mojibake(item.title or "(untitled)"),
                    meta=f"{item.source_type} · score {item.score:.3f} · coverage {item.term_coverage:.2f}",
                    body=fix_mojibake(snippet(item.text, query, width=240)),
                    url=item.url,
                )
        else:
            rows = db.rows_to_dicts(
                db.query(
                    "SELECT uuid, title, source_type, url, summary FROM documents WHERE title LIKE ? OR body LIKE ? LIMIT ?",
                    (like, like, limit),
                )
            )
            for index, row in enumerate(rows, start=1):
                ui.coded_item(
                    code=f"K.{index:02d}",
                    title=fix_mojibake(row["title"] or "(untitled)"),
                    meta=row["source_type"],
                    body=fix_mojibake(row.get("summary") or ""),
                    url=row.get("url"),
                )
        ui.rule()

    if "Events" in stores:
        ui.eyebrow("Calendar events")
        rows = db.rows_to_dicts(
            db.query(
                "SELECT * FROM events WHERE title LIKE ? OR description LIKE ? ORDER BY start_at DESC LIMIT ?",
                (like, like, limit),
            )
        )
        if not rows:
            ui.empty_state("No event matched.")
        for index, row in enumerate(rows, start=1):
            ui.coded_item(
                code=f"E.{index:02d}",
                title=fix_mojibake(row["title"]),
                meta=f"{humanise(row['start_at'], '%d %b %Y, %H:%M')} · {row.get('event_type')}",
                body=fix_mojibake(row.get("description") or "")[:220],
                url=row.get("meeting_link"),
            )
        ui.rule()

    if "LinkedIn posts" in stores:
        ui.eyebrow("LinkedIn posts")
        rows = db.rows_to_dicts(
            db.query(
                "SELECT * FROM linkedin_posts WHERE title LIKE ? ORDER BY impressions DESC LIMIT ?", (like, limit)
            )
        )
        if not rows:
            ui.empty_state("No post matched.")
        for index, row in enumerate(rows, start=1):
            ui.coded_item(
                code=f"L.{index:02d}",
                title=fix_mojibake(row.get("title") or "(no title)")[:120],
                meta=f"{humanise(row.get('posted_at'), '%d %b %Y')} · {int(row.get('impressions') or 0):,} impressions",
                body=f"engagement {float(row.get('engagement_rate') or 0):.3f} · {row.get('author') or '—'}",
                url=row.get("url"),
            )
        ui.rule()

    if "News" in stores:
        ui.eyebrow("News")
        rows = db.rows_to_dicts(
            db.query(
                "SELECT * FROM news_articles WHERE headline LIKE ? OR body LIKE ? ORDER BY published_at DESC LIMIT ?",
                (like, like, limit),
            )
        )
        if not rows:
            ui.empty_state("No article matched.")
        for index, row in enumerate(rows, start=1):
            ui.coded_item(
                code=f"N.{index:02d}",
                title=fix_mojibake(row["headline"]),
                meta=f"{row.get('source') or '—'} · {humanise(row.get('published_at'), '%d %b %Y')}",
                body=fix_mojibake(row.get("summary") or "")[:220],
                url=row.get("url"),
            )
        ui.rule()

    if "Crawled pages" in stores:
        ui.eyebrow("Crawled pages")
        rows = db.rows_to_dicts(
            db.query(
                "SELECT url, title, author, published_at, word_count FROM pages WHERE title LIKE ? OR body LIKE ? LIMIT ?",
                (like, like, limit),
            )
        )
        if not rows:
            ui.empty_state("No page matched. The website index is empty until a crawl has run.")
        for index, row in enumerate(rows, start=1):
            ui.coded_item(
                code=f"P.{index:02d}",
                title=fix_mojibake(row["title"] or row["url"]),
                meta=f"{row.get('author') or '—'} · {humanise(row.get('published_at'), '%d %b %Y')} · {row.get('word_count')} words",
                url=row["url"],
            )
