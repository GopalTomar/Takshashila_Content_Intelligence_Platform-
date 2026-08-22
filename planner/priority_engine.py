"""Daily priority engine.

Each candidate priority carries a score built from named components, so the ranking can be
audited rather than trusted. Bands are cut on the score, and every entry stores the records
that produced it.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List, Optional

from analytics import linkedin_analytics as la
from database import db
from news.correlate import top_correlated_news
from planner.weekly_planner import content_opportunities
from utils.dates import now_local, parse_datetime
from utils.logging_utils import get_logger

log = get_logger(__name__)

BANDS = [(8.0, "Critical"), (5.5, "High"), (3.0, "Medium"), (0.0, "Low")]


def _band(score: float) -> str:
    for threshold, label in BANDS:
        if score >= threshold:
            return label
    return "Low"


def _event_candidates(reference) -> List[Dict[str, Any]]:
    horizon = (reference + timedelta(days=14)).isoformat()
    rows = db.query(
        "SELECT * FROM events WHERE start_at >= ? AND start_at <= ? ORDER BY start_at",
        (reference.isoformat(), horizon),
    )
    candidates = []
    for row in db.rows_to_dicts(rows):
        start = parse_datetime(row["start_at"])
        if not start:
            continue
        days_away = max(0, (start.date() - reference.date()).days)
        proximity = max(0.0, 6.0 - days_away * 0.5)
        audience_weight = 3.0 if row.get("audience") == "External" else 0.5
        type_weight = {"Public Event": 2.0, "Course": 1.5, "Workshop": 1.5, "Podcast": 1.0}.get(row.get("event_type"), 0.0)
        score = proximity + audience_weight + type_weight
        candidates.append(
            {
                "title": f"Prepare promotion for {row['title']}",
                "score": round(score, 2),
                "components": {
                    "proximity": round(proximity, 2),
                    "audience": audience_weight,
                    "event_type": type_weight,
                },
                "rationale": (
                    f"{row.get('event_type') or 'Event'} in {days_away} day(s) on "
                    f"{start.strftime('%d %b %Y, %H:%M')}, audience recorded as {row.get('audience')}."
                ),
                "evidence": [{"type": "event", "id": row["id"], "title": row["title"], "start": row["start_at"]}],
            }
        )
    return candidates


def _news_candidates(reference) -> List[Dict[str, Any]]:
    candidates = []
    for article in top_correlated_news(limit=15):
        if not article.get("links"):
            continue
        published = parse_datetime(article.get("published_at"))
        age_days = (reference - published).days if published else 99
        if age_days > 7:
            continue
        recency = max(0.0, 4.0 - age_days * 0.6)
        strength = min(4.0, float(article["links"]) * 0.8)
        score = recency + strength
        candidates.append(
            {
                "title": f"Respond to: {article['headline'][:110]}",
                "score": round(score, 2),
                "components": {"recency": round(recency, 2), "internal_links": round(strength, 2)},
                "rationale": (
                    f"Published {age_days} day(s) ago with {article['links']} correlated internal items "
                    f"(best score {float(article['best_score']):.2f})."
                ),
                "evidence": [
                    {"type": "news", "id": article["id"], "title": article["headline"], "url": article.get("url")}
                ],
            }
        )
    return candidates


def _gap_candidates() -> List[Dict[str, Any]]:
    candidates = []
    for opportunity in content_opportunities(limit=8):
        weight = {
            "Under-promoted": 4.0,
            "Live in the news, silent on the page": 3.5,
            "Events outpacing promotion": 3.0,
            "Unsupported by research": 2.0,
            "Over-posted": 1.5,
        }.get(opportunity["signal"], 1.0)
        candidates.append(
            {
                "title": f"Address content gap: {opportunity['theme']} ({opportunity['signal']})",
                "score": round(weight, 2),
                "components": {"gap_type": weight},
                "rationale": opportunity["reading"],
                "evidence": [{"type": "analytics", **opportunity}],
            }
        )
    return candidates


def _cadence_candidates(reference) -> List[Dict[str, Any]]:
    """Posting cadence against the recent norm."""
    frequency = la.posting_frequency(weeks=12)
    if len(frequency) < 4:
        return []
    counts = [row["posts"] for row in frequency[:-1]]
    typical = sum(counts) / len(counts)
    current = frequency[-1]["posts"]
    if current >= typical * 0.7:
        return []
    shortfall = typical - current
    return [
        {
            "title": "Posting volume is below the recent norm",
            "score": round(min(5.0, 2.0 + shortfall * 0.3), 2),
            "components": {"cadence_shortfall": round(shortfall, 2)},
            "rationale": (
                f"{current} posts recorded this week against a 12-week average of {typical:.1f}."
            ),
            "evidence": [{"type": "analytics", "metric": "posting frequency", "weeks": frequency[-6:]}],
        }
    ]


def _backlog_candidates() -> List[Dict[str, Any]]:
    """Checklist items left pending from earlier days."""
    rows = db.query(
        "SELECT item_date, text, priority FROM checklist_items WHERE status = 'Pending' AND item_date < ? ORDER BY item_date",
        (now_local().date().isoformat(),),
    )
    if not rows:
        return []
    overdue = db.rows_to_dicts(rows)
    return [
        {
            "title": f"Clear {len(overdue)} overdue checklist item(s)",
            "score": round(min(6.0, 2.0 + len(overdue) * 0.5), 2),
            "components": {"overdue_items": len(overdue)},
            "rationale": f"Oldest outstanding item dates from {overdue[0]['item_date']}.",
            "evidence": [{"type": "checklist", "items": overdue[:10]}],
        }
    ]


def compute_priorities(reference: Optional[Any] = None, limit: int = 12) -> List[Dict[str, Any]]:
    """Rank today's priorities and store them."""
    db.init_db()
    moment = reference or now_local()
    candidates = (
        _event_candidates(moment)
        + _news_candidates(moment)
        + _gap_candidates()
        + _cadence_candidates(moment)
        + _backlog_candidates()
    )
    ranked = sorted(candidates, key=lambda item: -item["score"])[:limit]

    run_date = moment.date().isoformat()
    db.execute("DELETE FROM priorities WHERE run_date = ?", (run_date,))
    rows = []
    for position, candidate in enumerate(ranked, start=1):
        candidate["rank"] = position
        candidate["band"] = _band(candidate["score"])
        rows.append(
            (
                run_date,
                position,
                candidate["band"],
                candidate["title"],
                candidate["rationale"],
                db.dumps({"evidence": candidate["evidence"], "components": candidate["components"]}),
                candidate["score"],
                now_local().isoformat(),
            )
        )
    db.executemany(
        "INSERT INTO priorities(run_date, rank, band, title, rationale, evidence, score, created_at) VALUES (?,?,?,?,?,?,?,?)",
        rows,
    )
    db.set_state("last_priority_run", now_local().isoformat())
    return ranked


def todays_priorities(run_date: Optional[str] = None) -> List[Dict[str, Any]]:
    day = run_date or now_local().date().isoformat()
    rows = db.rows_to_dicts(db.query("SELECT * FROM priorities WHERE run_date = ? ORDER BY rank", (day,)))
    if not rows:
        return compute_priorities()
    for row in rows:
        payload = db.loads(row.get("evidence"), {})
        row["evidence"] = payload.get("evidence", []) if isinstance(payload, dict) else []
        row["components"] = payload.get("components", {}) if isinstance(payload, dict) else {}
    return rows
