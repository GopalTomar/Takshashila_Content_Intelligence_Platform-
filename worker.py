"""Always-on scheduler worker — the reliable way to fire the Monday 06:00 pipeline.

Streamlit Community Cloud puts an app to sleep when no one is viewing it, so an in-process
scheduler there will miss a 06:00 Monday run. Two robust deployment shapes fix that:

1. Run this worker as an always-on process (Railway "worker", a small VM, Render
   background worker, systemd service). It holds a blocking APScheduler that fires the
   weekly pipeline (Monday 06:00 Asia/Kolkata by default) plus the daily refreshes.
   The Streamlit app then only *reads* the results — it never needs to stay awake.

       python worker.py

2. Or keep no long-lived process at all and let an external scheduler invoke the CLI
   once a week (see DEPLOYMENT_MONDAY_PIPELINE.md):

       python scripts/manage.py weekly-run

This worker optionally runs the pipeline once on boot (RUN_ON_STARTUP=true) so a fresh
deployment is not blank until the first Monday.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import settings  # noqa: E402
from database import db  # noqa: E402
from utils.logging_utils import get_logger  # noqa: E402

log = get_logger(__name__)


def main() -> None:
    db.init_db()
    log.info(
        "TCIP worker starting: weekly %s %02d:%02d %s (pipeline=%s)",
        settings.crawl_schedule_day,
        settings.crawl_schedule_hour,
        settings.crawl_schedule_minute,
        settings.timezone,
        settings.weekly_pipeline_enabled,
    )

    if os.environ.get("RUN_ON_STARTUP", "false").lower() in {"1", "true", "yes"}:
        log.info("RUN_ON_STARTUP set — running the weekly pipeline once before scheduling")
        try:
            from planner.weekly_pipeline import run_weekly_pipeline

            run_weekly_pipeline(use_llm=settings.weekly_pipeline_use_llm)
        except Exception:
            log.exception("Startup pipeline run failed; continuing to scheduler")

    from crawler.scheduler import start_scheduler

    # Blocking scheduler keeps this process alive so the cron triggers actually fire.
    start_scheduler(block=True)


if __name__ == "__main__":
    main()
