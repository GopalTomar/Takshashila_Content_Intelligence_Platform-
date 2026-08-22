"""Home: today's priorities, upcoming events, and the state of the index."""
from __future__ import annotations

from datetime import timedelta

import pandas as pd
import plotly.express as px
import streamlit as st

from analytics import linkedin_analytics as la
from dashboard import components as ui
from dashboard.theme import apply_chart_style, page_header
from database import db
from utils.text import fix_mojibake
from news.correlate import top_correlated_news
from planner.checklist import progress
from planner.priority_engine import todays_priorities
from utils.dates import humanise, now_local


def render() -> None:
    page_header(
        "Content Intelligence",
        "Home · " + now_local().strftime("%A, %d %B %Y"),
        "Every item on this page carries the record that produced it.",
    )

    counts = db.table_counts()
    analytics = la.cached_analytics()
    summary = analytics.get("summary", {})
    checklist = progress()

    ui.kpi_row(
        [
            {
                "label": "Knowledge base",
                "value": f"{counts['documents']:,}",
                "context": f"{counts['chunks']:,} chunks · {counts['pages']:,} crawled pages",
            },
            {
                "label": "Calendar events",
                "value": f"{counts['events']:,}",
                "context": f"{_upcoming_count()} in the next 14 days",
            },
            {
                "label": "LinkedIn posts",
                "value": f"{summary.get('posts_total', 0):,}",
                "context": (
                    f"{summary.get('posts_with_metrics', 0):,} with metrics · median "
                    f"{int(summary.get('median_impressions') or 0):,} impressions"
                ),
            },
            {
                "label": "Checklist today",
                "value": f"{checklist['done']}/{checklist['total']}",
                "context": f"{checklist['percent']}% complete",
            },
        ]
    )

    left, right = st.columns([3, 2], gap="large")

    with left:
        ui.eyebrow("Today's priorities")
        st.markdown("### Ranked by the priority engine")
        priorities = todays_priorities()
        if not priorities:
            ui.empty_state("No priorities computed yet.", "Run the priority engine from Admin.")
        for priority in priorities[:6]:
            ui.coded_item(
                code=f"P.{priority.get('rank', 0):02d}",
                title=fix_mojibake(priority["title"]),
                meta=f"{priority.get('band')} · score {priority.get('score')}",
                body=priority.get("rationale"),
            )
            ui.evidence_block(priority.get("evidence", []), caption="Evidence for this priority")

        ui.rule()
        ui.eyebrow("News with the strongest internal footprint")
        articles = [item for item in top_correlated_news(limit=6) if item.get("links")]
        if not articles:
            ui.empty_state(
                "No correlated news yet.",
                "Refresh the news feed from Admin or the Current News section.",
            )
        for article in articles:
            st.markdown(
                f"**{article['headline']}**  \n"
                f"<span class='tk-muted'>{article.get('source') or 'source not recorded'} · "
                f"{humanise(article.get('published_at'), '%d %b %Y')} · "
                f"{article['links']} internal links · best score {float(article['best_score']):.2f}</span>",
                unsafe_allow_html=True,
            )

    with right:
        ui.eyebrow("Next 14 days")
        st.markdown("### Calendar")
        events = _upcoming_events()
        if not events:
            ui.empty_state("Nothing scheduled in the calendar export for the next fortnight.")
        for event in events[:8]:
            ui.coded_item(
                code=f"E.{event['id'][:4].upper()}",
                title=fix_mojibake(event["title"]),
                meta=humanise(event["start_at"], "%a %d %b, %H:%M"),
                body=f"{event.get('event_type') or 'Event'} · {event.get('audience') or 'audience not recorded'}",
            )

        ui.rule()
        ui.eyebrow("Reach, last 60 days")
        daily = la.growth_trend(window_days=60)
        if daily:
            frame = pd.DataFrame(daily)
            frame["metric_date"] = pd.to_datetime(frame["metric_date"])
            figure = px.area(frame, x="metric_date", y="impressions_total", labels={"metric_date": "", "impressions_total": "Impressions"})
            st.plotly_chart(apply_chart_style(figure, height=220, legend=False), width="stretch")
        else:
            ui.empty_state("No daily metrics ingested.")

    ui.rule()
    if counts["pages"] == 0:
        ui.data_quality_note(
            "The website has not been crawled in this environment, so the knowledge base currently holds "
            "calendar and LinkedIn records only. Research-backed recommendations stay thin until the crawl runs."
        )


def _upcoming_events():
    start = now_local().isoformat()
    end = (now_local() + timedelta(days=14)).isoformat()
    return db.rows_to_dicts(
        db.query("SELECT * FROM events WHERE start_at >= ? AND start_at <= ? ORDER BY start_at", (start, end))
    )


def _upcoming_count() -> int:
    return len(_upcoming_events())
