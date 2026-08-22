"""Marketing analytics: what the LinkedIn exports actually show."""
from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st

from analytics import linkedin_analytics as la
from dashboard import components as ui
from dashboard.theme import apply_chart_style, page_header
from database import db
from ingest.linkedin_ingest import ingest_linkedin
from utils.text import sanitise_text
from utils.dates import humanise


def render() -> None:
    page_header(
        "Marketing Analytics",
        "LinkedIn page exports",
        "Medians are used throughout: one viral post would otherwise dominate every average.",
    )

    analytics = la.cached_analytics()
    summary = analytics["summary"]

    if summary["posts_total"] == 0:
        ui.empty_state("No LinkedIn data ingested.", "Place the exports in data/raw and reload from Admin.")
        return

    ui.kpi_row(
        [
            {"label": "Posts", "value": f"{summary['posts_total']:,}", "context": f"{summary['posts_with_metrics']:,} carry engagement metrics"},
            {"label": "Impressions", "value": f"{summary['impressions_total']:,}", "context": f"{summary['first_post']} to {summary['last_post']}"},
            {"label": "Median engagement rate", "value": f"{summary['median_engagement_rate']:.3f}", "context": f"median {int(summary['median_impressions']):,} impressions per post"},
            {"label": "Clicks", "value": f"{summary['clicks_total']:,}", "context": f"{summary['reactions_total']:,} reactions · {summary['comments_total']:,} comments"},
        ]
    )

    tabs = st.tabs(["Trend", "Timing", "Format & author", "Themes", "Top posts", "Readings"])

    with tabs[0]:
        ui.eyebrow("Daily page metrics")
        daily = la.growth_trend(window_days=0)
        if daily:
            frame = pd.DataFrame(daily)
            frame["metric_date"] = pd.to_datetime(frame["metric_date"])
            metric = st.selectbox("Metric", ["impressions_total", "clicks_total", "reactions_total", "engagement_rate"])
            figure = px.line(frame, x="metric_date", y=metric, labels={"metric_date": "", metric: metric.replace("_", " ").title()})
            st.plotly_chart(apply_chart_style(figure, height=320, legend=False), width="stretch")
        ui.rule()
        ui.eyebrow("Posting cadence")
        frequency = la.posting_frequency(weeks=26)
        if frequency:
            frame = pd.DataFrame(frequency)
            figure = px.bar(frame, x="week", y="posts", labels={"week": "", "posts": "Posts"})
            st.plotly_chart(apply_chart_style(figure, height=260, legend=False), width="stretch")

    with tabs[1]:
        ui.eyebrow("By weekday")
        days = pd.DataFrame(la.by_day_of_week())
        figure = px.bar(days, x="day", y="median_engagement_rate", hover_data=["posts", "median_impressions"], labels={"day": "", "median_engagement_rate": "Median engagement rate"})
        st.plotly_chart(apply_chart_style(figure, height=300, legend=False), width="stretch")
        st.dataframe(days, hide_index=True, width="stretch")

        ui.rule()
        ui.eyebrow("By hour")
        hours = la.by_hour()
        ui.data_quality_note(hours["note"] + f" Sample size: {hours['sample_size']} posts.")
        if hours["rows"]:
            frame = pd.DataFrame(hours["rows"])
            figure = px.bar(frame, x="hour", y="median_engagement_rate", hover_data=["posts"], labels={"hour": "Hour of day", "median_engagement_rate": "Median engagement rate"})
            st.plotly_chart(apply_chart_style(figure, height=280, legend=False), width="stretch")

    with tabs[2]:
        left, right = st.columns(2, gap="large")
        with left:
            ui.eyebrow("By format")
            formats = pd.DataFrame(la.by_format())
            st.dataframe(formats, hide_index=True, width="stretch")
            measured = formats[formats["measured"] >= 5]
            if not measured.empty:
                figure = px.bar(measured, x="format", y="median_engagement_rate", labels={"format": "", "median_engagement_rate": "Median engagement rate"})
                st.plotly_chart(apply_chart_style(figure, height=260, legend=False), width="stretch")
        with right:
            ui.eyebrow("By publishing account")
            authors = pd.DataFrame(la.by_author())
            st.dataframe(authors, hide_index=True, width="stretch")
            ui.data_quality_note(
                "'Author' is the account that published the post, which need not be the researcher who wrote the underlying work."
            )

    with tabs[3]:
        ui.eyebrow("Engagement by research theme")
        themes = pd.DataFrame(la.theme_performance())
        if themes.empty:
            ui.empty_state("No theme could be detected in the post titles.")
        else:
            figure = px.scatter(
                themes,
                x="posts",
                y="median_engagement_rate",
                size="total_impressions",
                hover_name="theme",
                labels={"posts": "Posts", "median_engagement_rate": "Median engagement rate"},
            )
            st.plotly_chart(apply_chart_style(figure, height=340, legend=False), width="stretch")
            st.dataframe(themes, hide_index=True, width="stretch")
            weak = la.underperforming_themes()
            if weak:
                ui.eyebrow("Below 70% of the median")
                st.dataframe(pd.DataFrame(weak), hide_index=True, width="stretch")

    with tabs[4]:
        metric = st.selectbox("Rank by", ["engagement_rate", "impressions", "clicks", "likes"])
        posts = la.top_posts(limit=20, metric=metric)
        for index, post in enumerate(posts, start=1):
            clean = sanitise_text(post.get("title") or "")
            # LinkedIn's "title" often holds the whole post; show a headline plus a short snippet.
            headline = clean.split("\n")[0][:110] if clean else "(no title recorded)"
            snippet_body = clean[len(headline):].strip()[:240] if len(clean) > len(headline) else ""
            author_line = f"{post.get('author') or '—'} · {la.format_label(post)}"
            ui.coded_item(
                code=f"T.{index:02d}",
                title=headline or "(no title recorded)",
                meta=f"{humanise(post.get('posted_at'), '%d %b %Y')} · {int(post.get('impressions') or 0):,} impressions · "
                f"engagement {float(post.get('engagement_rate') or 0):.3f}",
                body=(snippet_body + "  \n" if snippet_body else "") + author_line,
            )

    with tabs[5]:
        ui.eyebrow("Readings of the data")
        for index, item in enumerate(analytics.get("recommendations", []), start=1):
            ui.coded_item(code=f"M.{index:02d}", title=sanitise_text(item["observation"]), meta=item["area"], body=sanitise_text(item["implication"]))
        decay = analytics.get("decay", {})
        if decay:
            ui.definition_table(
                [
                    ("Recent window", f"{decay['window_days']} days"),
                    ("Recent posts", decay["recent_posts"]),
                    ("Recent median engagement", f"{decay['recent_median_engagement']:.4f}"),
                    ("Earlier median engagement", f"{decay['earlier_median_engagement']:.4f}"),
                    ("Change", f"{decay['change_percent']}%" if decay["change_percent"] is not None else "—"),
                ]
            )

    ui.rule()
    actions = st.columns([1, 1, 3])
    with actions[0]:
        if st.button("Recompute analytics →"):
            with st.spinner("Recomputing…"):
                la.refresh_analytics_cache()
            st.success("Analytics recomputed")
            st.rerun()
    with actions[1]:
        if st.button("Re-ingest exports →"):
            with st.spinner("Reading exports…"):
                result = ingest_linkedin()
            st.success(f"{result['posts']} post rows, {result['daily_metrics']} daily rows")
            st.rerun()
    st.caption(f"Computed at {humanise(analytics.get('computed_at'), '%d %b %Y, %H:%M')}.")
