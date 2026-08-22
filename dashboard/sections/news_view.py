"""Current news: ingestion status, the feed itself, and its thematic shape."""
from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st

from config.settings import settings
from dashboard import components as ui
from dashboard.theme import apply_chart_style, page_header
from database import db
import pandas as pd

from news.correlate import correlate_recent_news, policy_triage, triage_summary
from utils.text import fix_mojibake
from news.ingest import recent_articles, refresh_news
from utils.dates import humanise


def render() -> None:
    page_header(
        "Current News",
        "Multi-source intelligence · syndicated summaries",
        "Items come from every configured source — news, think tanks, research (arXiv), government portals, "
        "GitHub releases and news APIs — each through the same pipeline. Full texts behind paywalls are not taken.",
    )

    articles = recent_articles(limit=300)
    ui.kpi_row(
        [
            {"label": "Articles held", "value": f"{len(articles):,}", "context": f"lookback {settings.news_lookback_days} days"},
            {"label": "Sources", "value": len({article['source'] for article in articles if article.get('source')}), "context": "distinct feeds"},
            {"label": "Last refresh", "value": humanise(db.get_state("last_news_refresh"), "%d %b, %H:%M"), "context": "news ingestion job"},
            {"label": "Last correlation", "value": humanise(db.get_state("last_correlation_run"), "%d %b, %H:%M"), "context": "matched against the knowledge base"},
        ]
    )

    actions = st.columns([1, 1, 3])
    with actions[0]:
        if st.button("Refresh feeds →"):
            with st.spinner("Reading feeds…"):
                result = refresh_news()
            st.success(f"{result['added']} new article(s) from {result['feeds']} feed(s)")
            st.rerun()
    with actions[1]:
        if st.button("Correlate news →"):
            with st.spinner("Matching against the knowledge base…"):
                result = correlate_recent_news()
            st.success(f"{result['with_evidence']} of {result['articles']} articles matched internal work")
            st.rerun()

    ui.rule()
    ui.eyebrow("Where the intelligence comes from")
    type_rows = db.rows_to_dicts(db.query(
        "SELECT COALESCE(source_type,'news') AS source_type, COUNT(*) AS items FROM news_articles GROUP BY source_type ORDER BY items DESC"
    ))
    if type_rows:
        st.dataframe(pd.DataFrame(type_rows), hide_index=True, width="stretch")

    ui.rule()
    ui.eyebrow("Policy triage — what to build on")
    st.markdown(
        "Every ingested article is scored for how sound a basis it is for Takshashila's own policy work, from "
        "stored evidence — not opinion. The four ratings mean:"
    )
    st.markdown(
        "- **Strong candidate** — the institution already has research on this theme and the source is credible; "
        "build on it directly.\n"
        "- **Worth considering** — a credible fit with some existing work; a short explainer or commentary could cite it.\n"
        "- **Monitor** — loosely related to existing work; watch rather than commit.\n"
        "- **Not a fit** — no existing Takshashila research connects; not a basis for policy work now."
    )
    st.caption("Run 'Correlate news' first if this is empty. Pick an article below to see the reasoning in full.")
    summary = triage_summary()
    if summary:
        ui.kpi_row(
            [
                {"label": "Strong candidates", "value": summary.get("Strong candidate", 0), "context": "build on these"},
                {"label": "Worth considering", "value": summary.get("Worth considering", 0), "context": "a credible fit"},
                {"label": "Monitor", "value": summary.get("Monitor", 0), "context": "watch, don't commit"},
                {"label": "Not a fit", "value": summary.get("Not a fit", 0), "context": "no research connects"},
            ]
        )
        band_filter = st.selectbox(
            "Show articles at least",
            ["Strong candidate", "Worth considering", "Monitor", "Not a fit"],
            index=1,
        )
        triaged = policy_triage(limit=60, min_band=band_filter)
        if triaged:
            frame = pd.DataFrame(
                [
                    {
                        "Policy fit": row.get("policy_band"),
                        "Score": round(row.get("policy_score") or 0, 3),
                        "Headline": fix_mojibake(row["headline"])[:80],
                        "Internal links": row.get("links"),
                        "Source": row.get("source") or "—",
                        "Published": (row.get("published_at") or "")[:10],
                        "URL": row.get("url") or "",
                    }
                    for row in triaged
                ]
            )
            st.dataframe(
                frame,
                hide_index=True,
                width="stretch",
                column_config={"URL": st.column_config.LinkColumn("URL", display_text="Open ↗")},
            )
            ui.rule()
            ui.eyebrow("Why is an article rated the way it is?")
            st.caption(
                "Pick an article to see why it earned its rating — the score components, and how the topic compares "
                "with Takshashila's existing internal research."
            )
            from news.correlate import explain_policy_fit

            choices = {row["id"]: fix_mojibake(row["headline"])[:90] for row in triaged}
            chosen = st.selectbox(
                "Article", list(choices.keys()), format_func=lambda key: choices[key], key="triage_explain"
            )
            if chosen:
                with st.spinner("Comparing against internal research…"):
                    explanation = explain_policy_fit(chosen)
                if explanation:
                    ui.policy_gauge(
                        {
                            "band": explanation["band"],
                            "score": explanation["score"],
                            "verdict": explanation["verdict"],
                            "reasoning": explanation["reasoning"],
                        }
                    )
                    left, right = st.columns(2, gap="large")
                    with left:
                        ui.eyebrow("How the score was built")
                        components = explanation["components"]
                        weights = explanation["weights"]
                        ui.definition_table(
                            [
                                ("Internal research depth", f"{components.get('internal_depth', 0):.2f} × {weights.get('internal_depth', 0):.2f}"),
                                ("Best research match", f"{components.get('research_match', 0):.2f} × {weights.get('research_match', 0):.2f}"),
                                ("Theme fit with the corpus", f"{components.get('theme_fit', 0):.2f} × {weights.get('theme_fit', 0):.2f}"),
                                ("Source quality", f"{components.get('source_quality', 0):.2f} × {weights.get('source_quality', 0):.2f}"),
                                ("Recency", f"{components.get('recency', 0):.2f} × {weights.get('recency', 0):.2f}"),
                            ]
                        )
                    with right:
                        ui.eyebrow("Compared with Takshashila's existing work")
                        st.markdown(explanation["comparison"])
                        internal = explanation["internal_documents"]
                        if internal:
                            st.markdown("**Existing internal research on these themes:**")
                            for document in internal[:6]:
                                title = fix_mojibake(document.get("title") or "(untitled)")
                                if document.get("url"):
                                    st.markdown(f"- [{title}]({document['url']}) · {document.get('source_type')}")
                                else:
                                    st.markdown(f"- {title} · {document.get('source_type')}")
                        else:
                            st.markdown("_No existing internal research on these themes — this would open new ground._")
        else:
            ui.empty_state("No articles in this band yet.")
    else:
        ui.data_quality_note(
            "No policy-fit scores yet. Press 'Correlate news' above; each article is then scored against the "
            "knowledge base and ranked here."
        )

    if not articles:
        ui.empty_state(
            "No articles ingested yet.",
            "Press 'Refresh feeds'. Outbound network access is required for this step.",
        )
        with st.expander("Configured sources"):
            from news.sources import load_source_specs

            for spec in load_source_specs():
                state = "on" if spec.enabled else "off"
                st.markdown(f"- **{spec.label}** — {spec.type} · {spec.source_type} · trust {spec.trust_tier} ({state})")
        return

    ui.rule()
    left, right = st.columns([2, 1], gap="large")
    with left:
        ui.eyebrow("Volume by day")
        frame = pd.DataFrame(articles)
        frame["published"] = pd.to_datetime(frame["published_at"], errors="coerce", utc=True)
        daily = frame.dropna(subset=["published"]).groupby(frame["published"].dt.date).size().reset_index()
        daily.columns = ["date", "articles"]
        if not daily.empty:
            figure = px.bar(daily, x="date", y="articles", labels={"date": "", "articles": "Articles"})
            st.plotly_chart(apply_chart_style(figure, height=250, legend=False), width="stretch")
    with right:
        ui.eyebrow("Themes in the feed")
        counts: dict[str, int] = {}
        for article in articles:
            for theme in db.loads(article.get("themes"), []):
                counts[theme] = counts.get(theme, 0) + 1
        if counts:
            theme_frame = pd.DataFrame(sorted(counts.items(), key=lambda item: -item[1])[:12], columns=["theme", "articles"])
            figure = px.bar(theme_frame, x="articles", y="theme", orientation="h", labels={"articles": "Articles", "theme": ""})
            st.plotly_chart(apply_chart_style(figure, height=250, legend=False), width="stretch")
        else:
            ui.empty_state("No themes matched the taxonomy.")

    ui.rule()
    ui.eyebrow("Feed")
    filters = st.columns(3)
    with filters[0]:
        theme_filter = st.selectbox("Theme", ["All"] + sorted(counts.keys()) if counts else ["All"])
    with filters[1]:
        source_filter = st.selectbox("Source", ["All"] + sorted({a["source"] for a in articles if a.get("source")}))
    with filters[2]:
        text_filter = st.text_input("Headline contains", "")

    view = articles
    if theme_filter != "All":
        view = [article for article in view if theme_filter in db.loads(article.get("themes"), [])]
    if source_filter != "All":
        view = [article for article in view if article.get("source") == source_filter]
    if text_filter:
        view = [article for article in view if text_filter.lower() in (article.get("headline") or "").lower()]

    st.caption(f"{len(view)} article(s).")
    for index, article in enumerate(view[:80], start=1):
        links = db.scalar("SELECT COUNT(*) FROM correlations WHERE news_id = ?", (article["id"],))
        ui.coded_item(
            code=f"N.{index:03d}",
            title=article["headline"],
            meta=f"{article.get('source') or '—'} · {humanise(article.get('published_at'), '%d %b %Y')} · {links} internal link(s)",
            body=(article.get("summary") or "")[:320],
        )
        if article.get("url"):
            st.markdown(f"<div class='tk-muted' style='margin:-0.6rem 0 0.8rem 0'><a href='{article['url']}'>Open article</a></div>", unsafe_allow_html=True)
