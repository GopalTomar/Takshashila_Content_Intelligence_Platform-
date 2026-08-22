"""Background automation.

Jobs
----
``weekly_pipeline``   the Monday-morning master job: crawl → calendar → LinkedIn →
                      news+correlate → gaps → planner+PDF → events-to-promote
                      (default: Monday 06:00 Asia/Kolkata, configurable in .env). Falls
                      back to ``weekly_crawl`` when WEEKLY_PIPELINE_ENABLED=false.
``weekly_crawl``      incremental site crawl, then re-chunk, re-embed and re-export
``daily_news``        news refresh followed by correlation against the knowledge base
``daily_analytics``   recompute LinkedIn analytics, priorities and today's checklist

The scheduler runs inside the Streamlit process by default so a single container is
enough; `python -m crawler.scheduler` runs it standalone for a server deployment.
"""
from __future__ import annotations

import threading
from typing import Any, Dict, Optional

from config.settings import settings
from database import db
from utils.dates import now_local
from utils.logging_utils import get_logger

log = get_logger(__name__)
_SCHEDULER = None
_LOCK = threading.Lock()


def job_weekly_crawl() -> Dict[str, Any]:
    from crawler.crawler import crawl_site
    from knowledge_base.builder import build_embeddings, export_knowledge_base, rebuild_chunks

    started = now_local().isoformat()
    try:
        crawl_result = crawl_site(mode="incremental")
        chunk_result = rebuild_chunks(source_types=["website", "pdf"])
        embed_result = build_embeddings(force=True)
        export_knowledge_base()
        payload = {"crawl": crawl_result, "chunks": chunk_result, "embeddings": embed_result}
        db.record_job("weekly_crawl", "success", db.dumps(payload), started_at=started)
        return payload
    except Exception as exc:
        log.exception("Weekly crawl failed")
        db.record_job("weekly_crawl", "failed", str(exc), started_at=started)
        return {"error": str(exc)}


def job_daily_news() -> Dict[str, Any]:
    from news.correlate import correlate_recent_news
    from news.ingest import refresh_news

    started = now_local().isoformat()
    try:
        news_result = refresh_news()
        correlation_result = correlate_recent_news()
        payload = {"news": news_result, "correlations": correlation_result}
        db.record_job("daily_news", "success", db.dumps(payload), started_at=started)
        return payload
    except Exception as exc:
        log.exception("Daily news refresh failed")
        db.record_job("daily_news", "failed", str(exc), started_at=started)
        return {"error": str(exc)}


def job_daily_analytics() -> Dict[str, Any]:
    from analytics.linkedin_analytics import refresh_analytics_cache
    from planner.checklist import generate_checklist
    from planner.priority_engine import compute_priorities

    started = now_local().isoformat()
    try:
        analytics = refresh_analytics_cache()
        priorities = compute_priorities()
        checklist = generate_checklist()
        payload = {
            "analytics": analytics.get("summary", {}),
            "priorities": len(priorities),
            "checklist_items": len(checklist),
        }
        db.record_job("daily_analytics", "success", db.dumps(payload), started_at=started)
        return payload
    except Exception as exc:
        log.exception("Daily analytics refresh failed")
        db.record_job("daily_analytics", "failed", str(exc), started_at=started)
        return {"error": str(exc)}


def job_weekly_pipeline() -> Dict[str, Any]:
    """The Monday-morning master job: run the entire content pipeline end to end.

    Crawl → calendar sync → LinkedIn/analytics → news+correlate → gaps → planner+PDF →
    events-to-promote, each stage isolated. This is what regenerates the roadmap so the
    marketing team opens the dashboard to fresh, evidence-grounded recommendations. It
    records its own detailed per-stage summary, so nothing extra is recorded here.
    """
    from planner.weekly_pipeline import run_weekly_pipeline

    return run_weekly_pipeline(use_llm=settings.weekly_pipeline_use_llm)


JOBS = {
    "weekly_pipeline": job_weekly_pipeline,
    "weekly_crawl": job_weekly_crawl,
    "daily_news": job_daily_news,
    "daily_analytics": job_daily_analytics,
}


def job_calendar_sync() -> Dict[str, Any]:
    """Incrementally sync Google Calendar, then embed any new/updated events.

    Only runs when the calendar feature is enabled. Rebuilding embeddings is scoped to the
    calendar source so the rest of the knowledge base is untouched, and it is skipped when the
    sync produced no changes.
    """
    from ingest.gcal_source import sync_calendar

    started = now_local().isoformat()
    try:
        result = sync_calendar()
        changed = result.get("new_or_updated", 0) + result.get("deleted", 0)
        if changed:
            from knowledge_base.builder import build_embeddings, rebuild_chunks

            rebuild_chunks(source_types=["calendar"])
            build_embeddings()
        db.record_job("calendar_sync", "success", db.dumps(result), started_at=started)
        return result
    except Exception as exc:
        log.exception("Calendar sync job failed")
        db.record_job("calendar_sync", "failed", str(exc), started_at=started)
        return {"error": str(exc)}


# The calendar job is registered only when the feature is enabled, so existing deployments
# that never configured a calendar are entirely unaffected.
if settings.gcal_enabled:
    JOBS["calendar_sync"] = job_calendar_sync


def run_job(name: str) -> Dict[str, Any]:
    """Run a job immediately, on the calling thread."""
    if name not in JOBS:
        raise KeyError(f"Unknown job: {name}")
    return JOBS[name]()


def start_scheduler(block: bool = False):
    """Start (or return) the background scheduler."""
    global _SCHEDULER
    with _LOCK:
        if _SCHEDULER is not None and _SCHEDULER.running:
            return _SCHEDULER
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
            from apscheduler.schedulers.blocking import BlockingScheduler
            from apscheduler.triggers.cron import CronTrigger
        except ImportError:
            log.warning("APScheduler is not installed; automation is disabled")
            return None

        scheduler = BlockingScheduler(timezone=settings.timezone) if block else BackgroundScheduler(timezone=settings.timezone)
        # The weekly slot (default Monday 06:00 Asia/Kolkata) runs the full pipeline and
        # regenerates the roadmap. If WEEKLY_PIPELINE_ENABLED=false it degrades to the
        # crawl-only weekly job, preserving the pre-v22 behaviour.
        weekly_job = job_weekly_pipeline if settings.weekly_pipeline_enabled else job_weekly_crawl
        weekly_id = "weekly_pipeline" if settings.weekly_pipeline_enabled else "weekly_crawl"
        scheduler.add_job(
            weekly_job,
            CronTrigger(
                day_of_week=settings.crawl_schedule_day,
                hour=settings.crawl_schedule_hour,
                minute=settings.crawl_schedule_minute,
                timezone=settings.timezone,
            ),
            id=weekly_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,  # if the container woke late, still run within the hour
        )
        scheduler.add_job(
            job_daily_news,
            CronTrigger(hour=7, minute=30, timezone=settings.timezone),
            id="daily_news",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            job_daily_analytics,
            CronTrigger(hour=8, minute=0, timezone=settings.timezone),
            id="daily_analytics",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # Calendar sync is scheduled only when the feature is enabled, leaving existing
        # deployments' job set unchanged.
        if settings.gcal_enabled:
            scheduler.add_job(
                job_calendar_sync,
                CronTrigger(hour=settings.gcal_sync_cron_hour, minute=15, timezone=settings.timezone),
                id="calendar_sync",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            if settings.gcal_sync_on_startup:
                scheduler.add_job(job_calendar_sync, id="calendar_sync_startup", replace_existing=True)
        scheduler.start()
        _SCHEDULER = scheduler
        db.set_state("scheduler_started_at", now_local().isoformat())
        log.info(
            "Scheduler started: %s %s %02d:%02d %s, news 07:30, analytics 08:00",
            "weekly pipeline" if settings.weekly_pipeline_enabled else "weekly crawl",
            settings.crawl_schedule_day,
            settings.crawl_schedule_hour,
            settings.crawl_schedule_minute,
            settings.timezone,
        )
        return scheduler


def scheduler_status() -> Dict[str, Any]:
    """Job list with next fire times, for the Admin page."""
    if _SCHEDULER is None or not getattr(_SCHEDULER, "running", False):
        return {"running": False, "jobs": [], "started_at": db.get_state("scheduler_started_at", None)}
    jobs = []
    for job in _SCHEDULER.get_jobs():
        jobs.append(
            {
                "id": job.id,
                "next_run": str(getattr(job, "next_run_time", "")),
                "trigger": str(job.trigger),
            }
        )
    return {"running": True, "jobs": jobs, "started_at": db.get_state("scheduler_started_at", None)}


def last_runs(limit: int = 20):
    return db.rows_to_dicts(db.query("SELECT * FROM job_runs ORDER BY started_at DESC LIMIT ?", (limit,)))


def shutdown() -> None:
    global _SCHEDULER
    if _SCHEDULER is not None:
        try:
            _SCHEDULER.shutdown(wait=False)
        except Exception:
            pass
        _SCHEDULER = None


if __name__ == "__main__":  # pragma: no cover
    log.info("Starting scheduler in blocking mode")
    start_scheduler(block=True)
