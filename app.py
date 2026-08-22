"""Takshashila Content Intelligence Platform — single Streamlit entry point.

Run with:  streamlit run app.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# Must be set before Streamlit's watcher starts. It otherwise imports every transformers
# submodule to inspect it, and the vision models fail on the absent torchvision, filling
# the console with tracebacks that have nothing to do with this app.
os.environ.setdefault("STREAMLIT_SERVER_FILE_WATCHER_TYPE", "poll")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import streamlit as st

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import settings  # noqa: E402
from dashboard import components as ui  # noqa: E402
from dashboard.theme import inject_css  # noqa: E402
from database import db  # noqa: E402
from utils.dates import humanise, now_local  # noqa: E402
from utils.logging_utils import get_logger  # noqa: E402

log = get_logger(__name__)

SECTIONS = {
    "Home": "dashboard.sections.home",
    "Calendar": "dashboard.sections.calendar_view",
    "Knowledge Base": "dashboard.sections.knowledge_base_view",
    "RAG Search": "dashboard.sections.rag_search",
    "Current News": "dashboard.sections.news_view",
    "Correlation Engine": "dashboard.sections.correlation_view",
    "Coverage Gaps": "dashboard.sections.gaps_view",
    "Content Planner": "dashboard.sections.planner_view",
    "Marketing Analytics": "dashboard.sections.analytics_view",
    "Daily Checklist": "dashboard.sections.checklist_view",
    "Universal Search": "dashboard.sections.search_view",
    "Admin": "dashboard.sections.admin_view",
}


@st.cache_resource(show_spinner=False)
def bootstrap() -> dict:
    """Prepare the database and, on first run, ingest whatever sits in data/raw."""
    db.init_db()
    result = {"initialised_at": now_local().isoformat(), "ingested": {}}

    if int(db.scalar("SELECT COUNT(*) FROM events")) == 0:
        from ingest.calendar_ingest import ingest_events

        result["ingested"]["calendar"] = ingest_events()
    if int(db.scalar("SELECT COUNT(*) FROM linkedin_posts")) == 0:
        from ingest.linkedin_ingest import ingest_linkedin

        result["ingested"]["linkedin"] = ingest_linkedin()
    if int(db.scalar("SELECT COUNT(*) FROM chunks")) == 0 and int(db.scalar("SELECT COUNT(*) FROM documents")) > 0:
        from knowledge_base.builder import build_embeddings, rebuild_chunks

        result["ingested"]["chunks"] = rebuild_chunks()
        result["ingested"]["embeddings"] = build_embeddings()

    if os.environ.get("TCIP_START_SCHEDULER", "false").lower() in {"1", "true", "yes"}:
        from crawler.scheduler import start_scheduler

        start_scheduler()
        result["scheduler"] = "started"
    return result


def sidebar() -> str:
    with st.sidebar:
        st.markdown(
            f"<div class='tk-eyebrow'>Takshashila Institution</div>"
            f"<div style=\"font-family:Lora,serif;font-size:1.1rem;font-weight:600;color:#620d3c;line-height:1.25\">"
            f"Content Intelligence</div>",
            unsafe_allow_html=True,
        )
        ui.rule()
        choice = st.radio("Section", list(SECTIONS.keys()), label_visibility="collapsed")
        ui.rule()

        counts = db.table_counts()
        st.markdown(
            f"<div class='tk-eyebrow'>Index</div>"
            f"<div class='tk-muted'>Pages {counts['pages']} · Documents {counts['documents']}<br>"
            f"Chunks {counts['chunks']} · Vectors {counts['embeddings']}<br>"
            f"Events {counts['events']} · Posts {counts['linkedin_posts']}<br>"
            f"News {counts['news_articles']}</div>",
            unsafe_allow_html=True,
        )
        ui.rule()

        from llm import groq_client

        model_state = "configured" if groq_client.available() else "not configured"
        degraded = bool(db.get_state("embedding_degraded", False))
        st.markdown(
            f"<div class='tk-eyebrow'>Engines</div>"
            f"<div class='tk-muted'>LLM: {model_state}<br>"
            f"Embeddings: {db.get_state('embedding_model', 'not built')}"
            f"{' (lexical fallback)' if degraded else ''}<br>"
            f"Last crawl: {humanise((db.get_state('last_crawl', {}) or {}).get('finished_at'), '%d %b %Y')}</div>",
            unsafe_allow_html=True,
        )
    return choice


def main() -> None:
    st.set_page_config(
        page_title=settings.app_title,
        page_icon=str(settings.assets_dir / "logo.png") if (settings.assets_dir / "logo.png").exists() else "🗼",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_css()
    bootstrap()
    section = sidebar()

    module_path = SECTIONS[section]
    module = __import__(module_path, fromlist=["render"])
    try:
        module.render()
    except Exception as exc:  # keep one broken section from taking down the app
        log.exception("Section %s failed", section)
        st.error(f"This section could not be rendered: {exc}")
        st.caption("The full traceback is in logs/tcip.log.")


if __name__ == "__main__":
    main()
