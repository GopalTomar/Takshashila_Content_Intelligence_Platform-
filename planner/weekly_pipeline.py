"""The Monday-morning content pipeline — one orchestrated run, end to end.

Before this module the platform had all the right stages but no single job that ran
them *in order* and left a fresh roadmap on the marketing team's desk. Jobs were
scattered (crawl on Tuesday, news daily, calendar separately) and the weekly planner
was never scheduled at all — someone had to open the dashboard and press a button.

``run_weekly_pipeline`` closes that gap. It runs the whole chain once, in the order the
data depends on:

    1. crawl the Takshashila site (incremental) → re-chunk → re-embed → export
    2. sync the Google Calendar (service account) → embed new/changed events
    3. re-ingest the LinkedIn export → refresh engagement analytics
    4. refresh external news → correlate every article against the knowledge base
    5. analyse coverage gaps (external interest high, internal research thin)
    6. build the weekly content plan and render the branded roadmap PDF
    7. collect the upcoming publishable events the marketing team should promote now

Design decisions that matter for a scheduled, unattended run:

* **Every stage is isolated.** A stage that raises is recorded as failed and the pipeline
  continues; a flaky news feed or an expired calendar token never costs you the roadmap.
* **Heavy imports are lazy**, inside each stage, so importing this module is cheap and a
  missing optional dependency only disables the stage that needs it.
* **The roadmap PDF is persisted** to ``data/roadmaps/roadmap_<ISO-week>.pdf`` with a
  stable ``roadmap_latest.pdf`` pointer, and the path is written to app state so the
  dashboard can show the freshest roadmap without regenerating it.
* **Nothing is invented.** The planner already leaves a day empty rather than filling it;
  this orchestrator only sequences real stages and reports exactly what each one did.

Entry points:
    run_weekly_pipeline()          run everything now, on the calling thread
    events_to_promote()            upcoming publishable events for the marketing team
    latest_roadmap_pdf()           path to the most recently persisted roadmap PDF
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from config.settings import settings
from database import db
from utils.dates import now_local
from utils.logging_utils import get_logger

log = get_logger(__name__)


# --- individual stages ------------------------------------------------------
# Each stage returns a plain dict summary and raises on genuine failure. The runner
# below catches, records and moves on, so the summary a stage returns is only ever the
# success shape; the failure shape is added by the runner.

def _stage_crawl() -> Dict[str, Any]:
    from crawler.crawler import crawl_site
    from knowledge_base.builder import build_embeddings, export_knowledge_base, rebuild_chunks

    crawl = crawl_site(mode="incremental")
    chunks = rebuild_chunks(source_types=["website", "pdf"])
    embed = build_embeddings(force=True)
    export_knowledge_base()
    return {"crawl": crawl, "chunks": chunks, "embeddings": embed}


def _stage_calendar() -> Dict[str, Any]:
    if not settings.gcal_enabled:
        return {"skipped": "calendar feature disabled (GCAL_ENABLED=false)"}
    from ingest.gcal_source import sync_calendar

    result = sync_calendar()
    changed = int(result.get("new_or_updated", 0)) + int(result.get("deleted", 0))
    if changed:
        from knowledge_base.builder import build_embeddings, rebuild_chunks

        rebuild_chunks(source_types=["calendar"])
        build_embeddings()
    return result


def _stage_linkedin() -> Dict[str, Any]:
    from analytics.linkedin_analytics import refresh_analytics_cache
    from ingest.linkedin_ingest import ingest_linkedin

    ingest = ingest_linkedin()
    analytics = refresh_analytics_cache()
    return {"ingest": ingest, "analytics": analytics.get("summary", analytics.get("computed_at"))}


def _stage_news() -> Dict[str, Any]:
    from news.correlate import correlate_recent_news
    from news.ingest import refresh_news

    news = refresh_news()
    correlations = correlate_recent_news()
    return {"news": news, "correlations": correlations}


def _stage_gaps() -> Dict[str, Any]:
    from news.gap_analysis import gap_report

    report = gap_report()
    themes = report.get("themes", report) if isinstance(report, dict) else report
    return {"gap_themes": len(themes) if hasattr(themes, "__len__") else 0}


def _stage_planner(use_llm: bool, model: Optional[str]) -> Dict[str, Any]:
    """Build the weekly plan, render the roadmap PDF and persist it.

    The plan itself is already persisted to the ``planner_runs`` table by
    ``build_week_plan``; here we additionally write the branded PDF to disk and record
    its path, which is what makes a fresh roadmap available to the dashboard and to
    anyone downloading it on Monday morning without opening Streamlit.
    """
    from planner.roadmap_pdf import build_roadmap_pdf
    from planner.weekly_planner import build_week_plan, content_opportunities

    plan = build_week_plan(use_llm=use_llm, model=model)
    opportunities = content_opportunities(limit=12)

    pdf_path: Optional[str] = None
    try:
        pdf_bytes = build_roadmap_pdf(plan, opportunities=opportunities)
        roadmaps_dir = settings.roadmaps_dir
        roadmaps_dir.mkdir(parents=True, exist_ok=True)
        week = str(plan.get("week", now_local().strftime("%G-W%V")))
        dated = roadmaps_dir / f"roadmap_{week}.pdf"
        dated.write_bytes(pdf_bytes)
        # Stable pointer to the newest roadmap, so the dashboard/download links never
        # need to know the week number.
        latest = roadmaps_dir / "roadmap_latest.pdf"
        latest.write_bytes(pdf_bytes)
        pdf_path = str(dated)
        db.set_state("latest_roadmap_pdf", {"week": week, "path": pdf_path, "at": now_local().isoformat()})
    except Exception as exc:  # a PDF failure must not lose the plan
        log.warning("Roadmap PDF render failed (plan still generated): %s", exc)

    recommended = sum(len(day.get("items", [])) for day in plan.get("days", []))
    return {
        "week": plan.get("week"),
        "recommended_items": recommended,
        "opportunities": len(opportunities),
        "pdf": pdf_path,
    }


def _stage_promote() -> Dict[str, Any]:
    events = events_to_promote()
    db.set_state("events_to_promote", {"at": now_local().isoformat(), "events": events})
    return {"events_to_promote": len(events)}


# --- public: events the marketing team should promote now -------------------

def events_to_promote(horizon_days: Optional[int] = None) -> List[Dict[str, Any]]:
    """Upcoming *publishable* events, soonest first, for the marketing team to push.

    Reuses the planner's own publishable-event filter, so internal meetings ("red scrub",
    stand-ups, 1:1s) never appear — only podcasts, courses, workshops, public events and
    programme-tagged sessions do. Each row carries a plain-language urgency flag so the
    dashboard can shout about anything happening within the next few days.
    """
    from planner.weekly_planner import _upcoming_events  # publishable filter, reused

    horizon = int(horizon_days if horizon_days is not None else settings.promote_horizon_days)
    now = now_local()
    # Naive datetime for comparison against stored ISO start times.
    start = datetime(now.year, now.month, now.day)
    events = _upcoming_events(start, start, horizon_days=horizon)

    rows: List[Dict[str, Any]] = []
    for ev in events:
        start_at = str(ev.get("start_at") or "")
        days_out: Optional[int] = None
        try:
            when = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
            days_out = (when.date() - now.date()).days
        except Exception:
            pass
        if days_out is not None and days_out < 0:
            continue  # already started/past
        urgency = "later"
        if days_out is not None:
            if days_out <= settings.promote_urgent_days:
                urgency = "urgent"
            elif days_out <= settings.promote_soon_days:
                urgency = "soon"
        rows.append(
            {
                "title": ev.get("title"),
                "start_at": start_at,
                "days_out": days_out,
                "event_type": ev.get("event_type"),
                "programme": ev.get("programme"),
                "location": ev.get("location"),
                "url": ev.get("url") or ev.get("html_link"),
                "urgency": urgency,
                "push": (
                    f"Promote now — {ev.get('title')} is "
                    + (f"in {days_out} day(s)" if days_out is not None else "coming up")
                    + "."
                    if urgency in {"urgent", "soon"}
                    else f"On the horizon — {ev.get('title')}."
                ),
            }
        )
    rows.sort(key=lambda r: (r["days_out"] if r["days_out"] is not None else 9999))
    return rows


def latest_roadmap_pdf() -> Optional[Path]:
    """Path to the most recently persisted roadmap PDF, if any."""
    state = db.get_state("latest_roadmap_pdf", None)
    if isinstance(state, dict) and state.get("path"):
        p = Path(state["path"])
        if p.exists():
            return p
    fallback = settings.roadmaps_dir / "roadmap_latest.pdf"
    return fallback if fallback.exists() else None


# --- the orchestrator --------------------------------------------------------

# Ordered stages. Editing this list is the whole knob for what the Monday run does.
_STAGES: List[tuple] = [
    ("crawl", _stage_crawl),
    ("calendar", _stage_calendar),
    ("linkedin", _stage_linkedin),
    ("news", _stage_news),
    ("gaps", _stage_gaps),
    ("promote", _stage_promote),
]


def run_weekly_pipeline(
    use_llm: bool = False,
    model: Optional[str] = None,
    skip: Optional[List[str]] = None,
    progress: Optional[Callable[[str, str], None]] = None,
) -> Dict[str, Any]:
    """Run the full weekly content pipeline once, in order, on the calling thread.

    Args:
        use_llm:   polish the roadmap prose with the configured Groq model if available.
        model:     override the Groq model for the polish step.
        skip:      stage names to skip (e.g. ["crawl"] to regenerate without re-crawling).
        progress:  optional callback(stage, status) for a live UI — status is one of
                   "start", "ok", "failed", "skipped".

    Returns a structured summary: per-stage status + result, the overall status, and
    timings. Recorded to the ``job_runs`` table under ``weekly_pipeline`` so the Admin
    page shows exactly what happened, stage by stage.
    """
    skip = set(skip or [])
    started_iso = now_local().isoformat()
    t0 = now_local()
    stages: Dict[str, Any] = {}
    failures: List[str] = []

    def _emit(stage: str, status: str) -> None:
        if progress:
            try:
                progress(stage, status)
            except Exception:
                pass

    for name, fn in _STAGES:
        if name in skip:
            stages[name] = {"status": "skipped"}
            _emit(name, "skipped")
            continue
        _emit(name, "start")
        s0 = now_local()
        try:
            result = fn()
            stages[name] = {
                "status": "ok",
                "result": result,
                "seconds": round((now_local() - s0).total_seconds(), 2),
            }
            _emit(name, "ok")
            log.info("weekly_pipeline stage '%s' ok in %.1fs", name, (now_local() - s0).total_seconds())
        except Exception as exc:  # isolate: one bad stage never sinks the run
            stages[name] = {"status": "failed", "error": str(exc)[:400]}
            failures.append(name)
            _emit(name, "failed")
            log.exception("weekly_pipeline stage '%s' failed", name)

    # The planner runs last and only if its inputs are in place. It is intentionally
    # outside the loop above so it always sees the freshest news/calendar/analytics.
    if "planner" not in skip:
        _emit("planner", "start")
        s0 = now_local()
        try:
            stages["planner"] = {
                "status": "ok",
                "result": _stage_planner(use_llm=use_llm, model=model),
                "seconds": round((now_local() - s0).total_seconds(), 2),
            }
            _emit("planner", "ok")
        except Exception as exc:
            stages["planner"] = {"status": "failed", "error": str(exc)[:400]}
            failures.append("planner")
            _emit("planner", "failed")
            log.exception("weekly_pipeline stage 'planner' failed")
    else:
        stages["planner"] = {"status": "skipped"}
        _emit("planner", "skipped")

    overall = "success" if not failures else ("partial" if len(failures) < len(stages) else "failed")
    summary = {
        "status": overall,
        "started_at": started_iso,
        "finished_at": now_local().isoformat(),
        "seconds": round((now_local() - t0).total_seconds(), 2),
        "failed_stages": failures,
        "stages": stages,
    }
    db.set_state("last_weekly_pipeline", summary)
    db.record_job("weekly_pipeline", overall, db.dumps(summary), started_at=started_iso)
    log.info(
        "weekly_pipeline finished: %s in %.1fs (%d failed stage(s))",
        overall, summary["seconds"], len(failures),
    )
    return summary
