"""Daily checklist: today's work, with status, notes and its evidence."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard import components as ui
from dashboard.theme import apply_chart_style, page_header
from planner.checklist import STATUSES, add_manual_item, generate_checklist, get_checklist, history, progress, update_item
from utils.dates import now_local
from utils.text import fix_mojibake


def render() -> None:
    page_header(
        "Daily Checklist",
        "Generated from the plan, the calendar and the priority engine",
        "Statuses persist. Regenerating a day adds new items without disturbing what is already marked.",
    )

    controls = st.columns([1, 1, 2])
    with controls[0]:
        chosen_day = st.date_input("Date", value=now_local().date())
    with controls[1]:
        if st.button("Generate for this date →"):
            with st.spinner("Assembling…"):
                generate_checklist(for_date=chosen_day)
            st.rerun()

    items = get_checklist(chosen_day)
    stats = progress(chosen_day)
    ui.kpi_row(
        [
            {"label": "Items", "value": stats["total"], "context": f"{stats['pending']} pending"},
            {"label": "Done", "value": stats["done"], "context": f"{stats['percent']}% of the day"},
            {"label": "Deferred", "value": stats["deferred"], "context": "carried to another day"},
            {"label": "Date", "value": chosen_day.isoformat(), "context": chosen_day.strftime("%A")},
        ]
    )

    if not items:
        ui.empty_state("Nothing on the checklist for this date.", "Press 'Generate for this date'.")
    ui.rule()

    for index, item in enumerate(items, start=1):
        columns = st.columns([5, 1.4, 2])
        with columns[0]:
            ui.coded_item(
                code=f"C.{index:02d}",
                title=fix_mojibake(item["text"]),
                meta=f"{item['category']} · {item['priority']}",
                body=None,
            )
            reason = item.get("reason")
            if reason:
                st.markdown(
                    f"<div class='tk-muted' style='margin:-0.4rem 0 0.4rem 0'>"
                    f"<strong>Why this is here:</strong> {fix_mojibake(reason)}</div>",
                    unsafe_allow_html=True,
                )
        with columns[1]:
            status = st.selectbox(
                "Status",
                STATUSES,
                index=STATUSES.index(item["status"]) if item["status"] in STATUSES else 0,
                key=f"status_{item['id']}",
                label_visibility="collapsed",
            )
            if status != item["status"]:
                update_item(item["id"], status=status)
                st.rerun()
        with columns[2]:
            notes = st.text_input("Notes", value=item.get("notes") or "", key=f"notes_{item['id']}", label_visibility="collapsed", placeholder="Notes")
            if notes != (item.get("notes") or ""):
                update_item(item["id"], notes=notes)
        ui.evidence_block(item.get("evidence", []), caption="Evidence behind this item")

    ui.rule()
    ui.eyebrow("Add an item")
    columns = st.columns([4, 1, 1])
    with columns[0]:
        text = st.text_input("Task", placeholder="e.g. Prepare graphics for the geospatial webinar", label_visibility="collapsed")
    with columns[1]:
        priority = st.selectbox("Priority", ["Critical", "High", "Medium", "Low"], index=2, label_visibility="collapsed")
    with columns[2]:
        if st.button("Add →") and text.strip():
            add_manual_item(text.strip(), priority=priority, for_date=chosen_day)
            st.rerun()

    ui.rule()
    ui.eyebrow("Download this day's checklist")
    st.caption(
        "A branded PDF of the checklist for the selected date — every item with its priority, status, the reason "
        "it is on the list, and the evidence and links behind it."
    )
    if items:
        try:
            from planner.checklist_pdf import build_checklist_pdf

            pdf_bytes = build_checklist_pdf(items, chosen_day.isoformat())
            st.download_button(
                "Download checklist PDF ↓",
                data=pdf_bytes,
                file_name=f"takshashila_checklist_{chosen_day.isoformat()}.pdf",
                mime="application/pdf",
            )
        except ImportError:
            st.caption("Install reportlab for the PDF export: pip install reportlab")
    else:
        st.caption("Generate the checklist for this date first, then the PDF download will appear here.")

    ui.rule()
    ui.eyebrow("Completion, last 14 days")
    rows = history(days=14)
    if rows:
        frame = pd.DataFrame(rows)
        frame["done"] = frame["done"].fillna(0)
        figure = px.bar(frame, x="item_date", y=["done", "total"], barmode="overlay", labels={"item_date": "", "value": "Items"})
        st.plotly_chart(apply_chart_style(figure, height=260), width="stretch")
    else:
        ui.empty_state("No checklist history yet.")
