"""Content planner: the week ahead, assembled from evidence."""
from __future__ import annotations

from datetime import timedelta

import pandas as pd
import streamlit as st

from dashboard import components as ui
from dashboard.theme import page_header
from database import db
from utils.text import fix_mojibake
from llm import groq_client
from planner.weekly_planner import build_week_plan, content_opportunities, latest_plan
from utils.dates import iso_week, now_local


def render() -> None:
    page_header(
        "Content Planner",
        "Weekly calendar · evidence-backed",
        "Items are created only where the calendar, the news correlation or the analytics support them.",
    )

    controls = st.columns([1, 1, 2])
    with controls[0]:
        use_llm = st.toggle("Rephrase with the model", value=False, disabled=not groq_client.available())
    with controls[1]:
        regenerate = st.button("Generate plan →")

    # Current-week planner only. A "next week" plan built from today's news would be stale and
    # misleading for daily marketing decisions (Pranay's review), so the second-week option was
    # removed rather than hidden. Calendar and news ingestion are unaffected.
    reference = now_local()
    week = iso_week(reference)
    plan = latest_plan(week=week)

    if regenerate or plan is None:
        with st.spinner("Assembling the plan…"):
            plan = build_week_plan(reference=reference, use_llm=use_llm)

    inputs = plan.get("inputs", {})
    ui.kpi_row(
        [
            {"label": "Week", "value": plan["week"], "context": f"{plan['week_start']} to {plan['week_end']}"},
            {"label": "Planned items", "value": sum(len(day["items"]) for day in plan["days"]), "context": f"engine: {plan['engine']}"},
            {"label": "Events considered", "value": inputs.get("events_considered", 0), "context": "calendar horizon of 21 days"},
            {"label": "Correlated articles", "value": inputs.get("correlated_articles", 0), "context": "news with internal links"},
        ]
    )

    ui.rule()

    # Two views: a compact marketing schedule anyone can scan, and the full evidence-backed
    # detail. The marketing team usually wants the first; a researcher wants the second.
    marketing_tab, detail_tab = st.tabs(["Marketing schedule", "Full detail with evidence"])

    with marketing_tab:
        ui.eyebrow("The week at a glance")
        st.caption("What to publish, when, in what format and by whom — the view for the content and marketing team.")
        rows = []
        for day in plan["days"]:
            if not day["items"]:
                rows.append({"Day": day["day"], "Date": day["date"], "What to post": "— (no scheduled item)",
                             "Format": "", "Priority": "", "Suggested author": "", "Audience": ""})
                continue
            for item in day["items"]:
                rows.append({
                    "Day": day["day"],
                    "Date": day["date"],
                    "What to post": fix_mojibake(item["topic"]),
                    "Format": fix_mojibake(item["content_type"]),
                    "Priority": item["priority"],
                    "Suggested author": fix_mojibake(item.get("suggested_author") or "—"),
                    "Audience": item.get("audience") or "—",
                })
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        posted = sum(len(day["items"]) for day in plan["days"])
        active_days = sum(1 for day in plan["days"] if day["items"])
        st.caption(
            f"{posted} item(s) across {active_days} of 7 days. Empty days are deliberate — the planner leaves a day "
            "blank rather than invent a post without supporting evidence."
        )

    with detail_tab:
        for day in plan["days"]:
            st.markdown(f"#### {day['day']} · {day['date']}")
            if not day["items"]:
                st.markdown(f"<div class='tk-muted'>{day['note']}</div>", unsafe_allow_html=True)
                ui.rule()
                continue
            for index, item in enumerate(day["items"], start=1):
                code = f"{day['day'][:2].upper()}.{index:02d}"
                ui.coded_item(
                    code=code,
                    title=fix_mojibake(item["topic"]),
                    meta=f"{item['content_type']} · {item['priority']} · {item['audience']}",
                    body=fix_mojibake(item["reason"]),
                )
                ui.definition_table(
                    [
                        ("Suggested author", fix_mojibake(item["suggested_author"] or "—")),
                        ("Related publication", fix_mojibake(item.get("related_publication") or "—")),
                        ("Related event", fix_mojibake(item.get("related_event") or "—")),
                        ("Historical comparison", item["estimated_impact"]),
                    ]
                )
                ui.evidence_block(item.get("evidence", []), caption="Evidence for this item")
            ui.rule()

    ui.eyebrow("Content opportunities")
    st.markdown("### Where coverage and promotion diverge")
    opportunities = content_opportunities(limit=12)
    if not opportunities:
        ui.empty_state("No divergence detected between research, events and posts.")
    else:
        frame = pd.DataFrame(opportunities)
        st.dataframe(
            frame[["theme", "signal", "reading", "posts", "research_items", "events", "news_articles"]],
            hide_index=True,
            width="stretch",
        )
        if int(db.scalar("SELECT COUNT(*) FROM pages")) == 0:
            ui.data_quality_note(
                "The website has not been crawled here, so 'no research document' readings reflect an empty "
                "website index rather than an absence of published work."
            )

    ui.rule()
    ui.eyebrow("Download the roadmap")
    st.caption(
        "The PDF is a circulatable briefing: the week's figures, every scheduled item with its evidence and links, "
        "and the content opportunities — in the Takshashila house style."
    )
    columns = st.columns([1, 1, 3])
    with columns[0]:
        try:
            from planner.roadmap_pdf import build_roadmap_pdf

            pdf_bytes = build_roadmap_pdf(plan, opportunities=opportunities)
            st.download_button(
                "Download PDF roadmap ↓",
                data=pdf_bytes,
                file_name=f"takshashila_roadmap_{plan['week']}.pdf",
                mime="application/pdf",
            )
        except ImportError:
            st.caption("Install reportlab for the PDF export: pip install reportlab")
    with columns[1]:
        st.download_button(
            "Download JSON ↓",
            data=db.dumps(plan),
            file_name=f"takshashila_content_plan_{plan['week']}.json",
            mime="application/json",
        )
