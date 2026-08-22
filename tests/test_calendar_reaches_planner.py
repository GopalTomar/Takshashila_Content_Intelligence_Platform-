"""Regression tests for the calendar → planner path (the "0 Events considered" fix).

These lock in the root-cause fix: the weekly planner must (a) count upcoming publishable
events in `inputs.events_considered`, and (b) surface them as first-class Event promotion
items — including weekend events and events with no matching external news. They also guard
the shadowing bug from returning: the news loop must never clobber the calendar events list.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from database import db


@pytest.fixture()
def planner_db(tmp_path, monkeypatch):
    """A throwaway SQLite DB with a handful of known upcoming events, no news."""
    dbfile = tmp_path / "planner.sqlite3"
    monkeypatch.setattr("config.settings.settings.db_path", dbfile, raising=False)
    # Reset the process-level connection so it opens the temp DB.
    import database.db as dbmod

    monkeypatch.setattr(dbmod, "_CONN", None, raising=False)
    db.init_db()

    def add_event(uid, title, start_at, event_type="", programme="", audience="external", themes=None):
        db.execute(
            "INSERT OR REPLACE INTO events(uid,title,start_at,event_type,programme,audience,themes) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, title, start_at, event_type, programme, audience, db.dumps(themes or [])),
        )

    # A weekend in-week event, an urgent in-week event, and a further-out programme event.
    add_event("t-weekend", "Geospatial Webinar: SAR for Floods", "2026-08-22T16:00:00+05:30",
              "Webinar", "Geospatial Programme", themes=["Geospatial"])
    add_event("t-urgent", "All Things Policy LIVE recording", "2026-08-19T18:00:00+05:30",
              "Podcast", themes=["Public Policy"])
    add_event("t-future", "GCPP 46 Induction", "2026-09-05T09:30:00+05:30",
              "Course", "GCPP", themes=["Public Policy"])
    # Internal noise that must never surface.
    add_event("t-noise", "Weekly Red Scrub", "2026-08-20T10:00:00+05:30", "Internal")
    return dbfile


def _plan(reference=datetime(2026, 8, 17)):
    from planner.weekly_planner import build_week_plan

    return build_week_plan(reference=reference, use_llm=False)


def test_events_considered_is_not_zero(planner_db):
    """The headline symptom: upcoming publishable events must be counted, not reported as 0."""
    plan = _plan()
    assert plan["inputs"]["events_considered"] >= 3


def test_publishable_events_surface_as_items(planner_db):
    plan = _plan()
    event_items = [
        item
        for day in plan["days"]
        for item in day["items"]
        if item.get("content_type") == "Event promotion"
    ]
    assert event_items, "no Event promotion items were produced from upcoming events"
    titles = " ".join(i.get("related_event", "") for i in event_items)
    assert "Geospatial Webinar" in titles
    assert "All Things Policy" in titles


def test_weekend_event_lands_on_the_weekend(planner_db):
    plan = _plan()
    by_day = {day["day"]: day["items"] for day in plan["days"]}
    assert "Saturday" in by_day, "weekend days must be emitted so weekend events can surface"
    sat_titles = " ".join(i.get("related_event", "") for i in by_day["Saturday"])
    assert "Geospatial Webinar" in sat_titles


def test_urgent_event_is_flagged_critical(planner_db):
    plan = _plan()
    urgent = [
        item
        for day in plan["days"]
        for item in day["items"]
        if item.get("content_type") == "Event promotion" and "All Things Policy" in (item.get("related_event") or "")
    ]
    assert urgent and urgent[0]["priority"] == "Critical"


def test_internal_noise_never_surfaces(planner_db):
    plan = _plan()
    all_text = " ".join(
        (item.get("topic", "") + item.get("related_event", ""))
        for day in plan["days"]
        for item in day["items"]
    )
    assert "Red Scrub" not in all_text


def test_days_without_events_or_news_are_honestly_empty(planner_db):
    """A day with neither an event nor a news opportunity is left empty, not filled."""
    plan = _plan()
    empty = [day for day in plan["days"] if not day["items"]]
    for day in empty:
        assert day["note"] and "nothing has been invented" in day["note"].lower()
