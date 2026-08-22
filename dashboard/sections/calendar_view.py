"""Calendar: the institution's schedule, classified and filterable."""
from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard import components as ui
from dashboard.theme import apply_chart_style, page_header
from database import db
from utils.text import fix_mojibake
from ingest.calendar_ingest import ingest_events
from utils.dates import humanise, parse_datetime


def render() -> None:
    page_header(
        "Calendar",
        "Google Workspace export",
        "Events are classified by rules on the title and description; the rule that fired is shown with each item.",
    )

    events = db.rows_to_dicts(db.query("SELECT * FROM events ORDER BY start_at DESC"))
    if not events:
        ui.empty_state("No calendar events ingested.", "Place an events export in data/raw and reload from Admin.")
        return

    frame = pd.DataFrame(events)
    frame["start"] = pd.to_datetime(frame["start_at"], errors="coerce", utc=True)
    frame["day"] = frame["start"].dt.date

    filters = st.columns(4)
    with filters[0]:
        types = st.multiselect("Event type", sorted({event["event_type"] for event in events if event["event_type"]}))
    with filters[1]:
        audiences = st.multiselect("Audience", sorted({event["audience"] for event in events if event["audience"]}))
    with filters[2]:
        programmes = st.multiselect("Programme", sorted({event["programme"] for event in events if event["programme"]}))
    with filters[3]:
        search = st.text_input("Title contains", "")

    view = frame.copy()
    if types:
        view = view[view["event_type"].isin(types)]
    if audiences:
        view = view[view["audience"].isin(audiences)]
    if programmes:
        view = view[view["programme"].isin(programmes)]
    if search:
        view = view[view["title"].str.contains(search, case=False, na=False)]

    ui.kpi_row(
        [
            {"label": "Events", "value": f"{len(view):,}", "context": f"of {len(frame):,} in the export"},
            {"label": "External", "value": int((view["audience"] == "External").sum()), "context": "audience outside the institution"},
            {"label": "Recurring", "value": int(view["recurring"].fillna(0).sum()), "context": "flagged as recurring in Google Calendar"},
            {
                "label": "Median duration",
                "value": f"{int(view['duration_min'].median()) if view['duration_min'].notna().any() else 0} min",
                "context": "all-day items inflate this figure",
            },
        ]
    )

    ui.rule()
    left, right = st.columns([2, 1], gap="large")
    with left:
        ui.eyebrow("Distribution by type")
        counts = view["event_type"].value_counts().reset_index()
        counts.columns = ["event_type", "events"]
        figure = px.bar(counts, x="events", y="event_type", orientation="h", labels={"events": "Events", "event_type": ""})
        st.plotly_chart(apply_chart_style(figure, height=300, legend=False), width="stretch")
    with right:
        ui.eyebrow("Themes detected")
        theme_counts: dict[str, int] = {}
        for _, row in view.iterrows():
            for theme in db.loads(row.get("themes"), []):
                theme_counts[theme] = theme_counts.get(theme, 0) + 1
        if theme_counts:
            theme_frame = pd.DataFrame(sorted(theme_counts.items(), key=lambda item: -item[1]), columns=["theme", "events"])
            st.dataframe(theme_frame, hide_index=True, width="stretch")
        else:
            ui.empty_state("No themes matched the taxonomy for this selection.")

    ui.rule()
    ui.eyebrow("Timeline")
    timeline = view.dropna(subset=["start"]).sort_values("start")
    if not timeline.empty:
        figure = px.scatter(
            timeline,
            x="start",
            y="event_type",
            color="audience",
            hover_name="title",
            labels={"start": "", "event_type": ""},
        )
        st.plotly_chart(apply_chart_style(figure, height=300), width="stretch")

    ui.rule()
    ui.eyebrow("Events")
    for index, event in enumerate(view.to_dict("records")[:60], start=1):
        speakers = db.loads(event.get("speakers"), [])
        with st.expander(f"E.{index:02d}  {event['title']}  ·  {humanise(event.get('start_at'), '%a %d %b %Y, %H:%M')}"):
            ui.definition_table(
                [
                    ("Type", event.get("event_type") or "—"),
                    ("Audience", event.get("audience") or "—"),
                    ("Programme", event.get("programme") or "Not assigned — no title evidence"),
                    ("Start", humanise(event.get("start_at"))),
                    ("End", humanise(event.get("end_at"))),
                    ("Duration", f"{event.get('duration_min') or 0} minutes"),
                    ("Location", event.get("location") or "—"),
                    ("Attendees", event.get("attendee_count") or 0),
                    ("Speakers (inferred)", ", ".join(speakers) if speakers else "—"),
                    ("Themes", ", ".join(db.loads(event.get("themes"), [])) or "—"),
                    ("Status", event.get("status") or "—"),
                    ("Meeting link", event.get("meeting_link") or "—"),
                ]
            )
            if event.get("description"):
                st.markdown("**Description**")
                st.markdown(f"<div class='tk-muted'>{event['description'][:2000]}</div>", unsafe_allow_html=True)

    ui.rule()
    if st.button("Re-ingest calendar export →"):
        with st.spinner("Reading the calendar export…"):
            result = ingest_events()
        st.success(f"Ingested {result.get('ingested', 0)} events from {result.get('files')}")
        st.rerun()
