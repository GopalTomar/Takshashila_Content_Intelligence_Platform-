"""Daily checklist generated from the plan, the calendar and the priority engine.

Items are keyed on their source so re-generating a day does not duplicate or overwrite the
status a person has already set.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from database import db
from planner.priority_engine import todays_priorities
from planner.weekly_planner import build_week_plan, latest_plan
from utils.dates import iso_week, now_local, parse_datetime
from utils.logging_utils import get_logger

log = get_logger(__name__)
STATUSES = ["Pending", "Done", "Deferred"]


def _add_item(item_date: str, text: str, category: str, priority: str, evidence: Any, source_key: str, reason: str = "") -> bool:
    existing = db.query_one(
        "SELECT id FROM checklist_items WHERE item_date = ? AND source_key = ?", (item_date, source_key)
    )
    if existing:
        return False
    db.execute(
        """INSERT INTO checklist_items(item_date, text, category, priority, status, notes, evidence, reason, source_key, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            item_date,
            text,
            category,
            priority,
            "Pending",
            "",
            db.dumps(evidence),
            reason,
            source_key,
            now_local().isoformat(),
            now_local().isoformat(),
        ),
    )
    return True


def generate_checklist(for_date: Optional[date] = None) -> List[Dict[str, Any]]:
    """Create today's checklist from evidence. Existing items keep their status."""
    db.init_db()
    day = for_date or now_local().date()
    day_iso = day.isoformat()

    plan = latest_plan(week=iso_week(day)) or build_week_plan()
    for entry in plan.get("days", []):
        if entry.get("date") != day_iso:
            continue
        for position, item in enumerate(entry.get("items", [])):
            _add_item(
                day_iso,
                f"{item['content_type']}: {item['topic']}",
                category="Content plan",
                priority=item.get("priority", "Medium"),
                evidence=item.get("evidence", []),
                source_key=f"plan::{day_iso}::{position}",
                reason=item.get("reason") or "Scheduled in this week's evidence-backed content plan.",
            )

    rows = db.query(
        "SELECT * FROM events WHERE start_at >= ? AND start_at < ?",
        (f"{day_iso}T00:00:00", f"{(day + timedelta(days=1)).isoformat()}T00:00:00"),
    )
    for event in db.rows_to_dicts(rows):
        start = parse_datetime(event["start_at"])
        audience = event.get("audience") or "internal"
        _add_item(
            day_iso,
            f"Event today at {start.strftime('%H:%M') if start else 'time not recorded'}: {event['title']}",
            category="Calendar",
            priority="Critical" if event.get("audience") == "External" else "Medium",
            evidence=[{"type": "event", "id": event["id"], "title": event["title"], "start": event["start_at"]}],
            source_key=f"event::{event['id']}",
            reason=(
                f"A calendar event is scheduled today ({audience} audience). "
                + ("External events need promotion and same-day coverage." if event.get("audience") == "External"
                   else "Internal events may need preparation or notes.")
            ),
        )

    for priority in todays_priorities(run_date=day_iso)[:5]:
        _add_item(
            day_iso,
            priority["title"],
            category="Priority engine",
            priority=priority.get("band", "Medium"),
            evidence=priority.get("evidence", []),
            source_key=f"priority::{priority.get('rank')}",
            reason=priority.get("rationale") or priority.get("reason") or (
                "Ranked by the priority engine from its scored components "
                f"(score {priority.get('score', '—')}); acting today keeps it timely."
            ),
        )

    return get_checklist(day)


def get_checklist(for_date: Optional[date] = None) -> List[Dict[str, Any]]:
    day = (for_date or now_local().date()).isoformat()
    rows = db.rows_to_dicts(
        db.query(
            "SELECT * FROM checklist_items WHERE item_date = ? ORDER BY CASE priority "
            "WHEN 'Critical' THEN 0 WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END, id",
            (day,),
        )
    )
    for row in rows:
        row["evidence"] = db.loads(row.get("evidence"), [])
    return rows


def update_item(item_id: int, status: Optional[str] = None, notes: Optional[str] = None) -> None:
    fields, params = [], []
    if status in STATUSES:
        fields.append("status = ?")
        params.append(status)
    if notes is not None:
        fields.append("notes = ?")
        params.append(notes)
    if not fields:
        return
    fields.append("updated_at = ?")
    params.extend([now_local().isoformat(), item_id])
    db.execute(f"UPDATE checklist_items SET {', '.join(fields)} WHERE id = ?", params)


def add_manual_item(text: str, category: str = "Manual", priority: str = "Medium", for_date: Optional[date] = None) -> None:
    day = (for_date or now_local().date()).isoformat()
    count = db.scalar("SELECT COUNT(*) FROM checklist_items WHERE item_date = ? AND source_key LIKE 'manual::%'", (day,))
    _add_item(day, text, category, priority, [{"type": "manual", "added_at": now_local().isoformat()}], f"manual::{count}")


def progress(for_date: Optional[date] = None) -> Dict[str, Any]:
    items = get_checklist(for_date)
    done = len([item for item in items if item["status"] == "Done"])
    deferred = len([item for item in items if item["status"] == "Deferred"])
    return {
        "total": len(items),
        "done": done,
        "pending": len(items) - done - deferred,
        "deferred": deferred,
        "percent": round(done / len(items) * 100) if items else 0,
    }


def history(days: int = 14) -> List[Dict[str, Any]]:
    start = (now_local().date() - timedelta(days=days)).isoformat()
    rows = db.query(
        """SELECT item_date, COUNT(*) AS total,
                  SUM(CASE WHEN status='Done' THEN 1 ELSE 0 END) AS done,
                  SUM(CASE WHEN status='Deferred' THEN 1 ELSE 0 END) AS deferred
           FROM checklist_items WHERE item_date >= ? GROUP BY item_date ORDER BY item_date""",
        (start,),
    )
    return db.rows_to_dicts(rows)
