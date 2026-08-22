# v22 — Unified Monday 06:00 weekly pipeline

The platform already had every stage the marketing brief asks for — a resilient site
crawler, 36 trust-tiered news sources (NYT/WSJ/WaPo/Xinhua/Mint/HT/Hindu weighted as
Pranay asked), op-ed ingestion from the News page, service-account calendar sync, LinkedIn
CSV ingestion de-weighted in references, coverage-gap analysis, an evidence-gated editorial
engine, and a branded roadmap PDF. What it lacked was a **single scheduled job that runs
the whole chain in order and leaves a fresh roadmap on the desk every Monday morning.**
v22 adds exactly that, and nothing it didn't need.

## Added

- **`planner/weekly_pipeline.py` — the orchestrator.** `run_weekly_pipeline()` runs the
  full chain, in dependency order, on one call:
  crawl → calendar sync → LinkedIn + analytics → news + correlation → coverage gaps →
  weekly plan + roadmap PDF → events-to-promote.
  - **Every stage is isolated**: a stage that raises is recorded as failed and the run
    continues, so a flaky feed or an expired calendar token never costs you the roadmap.
    Overall status is `success`, `partial`, or `failed`, with per-stage timings.
  - **The roadmap PDF is persisted** to `data/roadmaps/roadmap_<ISO-week>.pdf` with a
    stable `roadmap_latest.pdf` pointer, and its path is written to app state.
  - Heavy imports are lazy (inside each stage), matching the codebase style, so a missing
    optional dependency only disables the stage that needs it.
- **`events_to_promote()`** — upcoming *publishable* events (never internal meetings; reuses
  the planner's own "red scrub" filter), flagged `urgent` / `soon` / `later` by days-out,
  each with a plain "Promote now — …" push line for the marketing team. Persisted to state
  each run.
- **Master weekly job** `weekly_pipeline` in `crawler/scheduler.py`, registered in the
  Monday slot. Falls back to the old crawl-only `weekly_crawl` if
  `WEEKLY_PIPELINE_ENABLED=false`. `misfire_grace_time=3600` so a container that woke late
  still runs within the hour.
- **CLI**: `python scripts/manage.py weekly-run [--llm] [--skip crawl,news]`
  (alias `run-all`) — the whole pipeline on demand, for external schedulers where an
  in-process scheduler can't stay alive (Streamlit Cloud, GitHub Actions, systemd).
- **`worker.py` + `Procfile`** — an always-on scheduler process for Railway / Render / a VM,
  with an optional `RUN_ON_STARTUP=true` first run.
- **Admin → Run weekly pipeline →** — runs the whole chain from the dashboard with a live
  per-stage read-out, and shows the last run's status. `weekly_pipeline` is also selectable
  in the existing "Run now" job picker.
- **`DEPLOYMENT_MONDAY_PIPELINE.md`** — three deployment shapes (always-on worker; external
  cron on the CLI; in-process scheduler) with the Streamlit-sleeps caveat and a note that
  the DB / FAISS index / `data/roadmaps` must sit on persistent storage shared by the web
  and worker processes.

## Changed

- **Default schedule moved to Monday 06:00 Asia/Kolkata** (`config/settings.py` and `.env`):
  `CRAWL_SCHEDULE_DAY=mon`, `CRAWL_SCHEDULE_HOUR=6`. The bundled `.env` previously pinned
  Tuesday 09:00, which is why the job fired then; it is now Monday 06:00. Still fully
  env-overridable.
- `config/settings.py`: added `roadmaps_dir` (created on startup), the
  `weekly_pipeline_enabled` / `weekly_pipeline_use_llm` toggles, and the
  `promote_urgent_days` / `promote_soon_days` / `promote_horizon_days` thresholds.

## Not changed (deliberately)

The trust-tier weighting, LinkedIn evidence de-prioritisation, calendar-noise blocklist,
cross-week de-duplication, newsworthiness gating and the 12 dashboard sections were already
correct and are left untouched. This release sequences and schedules what you built; it does
not rewrite it.

## Verified in this build

- All changed/new modules byte-compile and import.
- Scheduler registers `weekly_pipeline` with next run **Mon 2026-08-17 06:00:00 +05:30**.
- `events_to_promote()` surfaced 16 publishable events from the 43 bundled calendar records,
  internal noise filtered, urgency/days-out correct.
- `run_weekly_pipeline()` end-to-end: stages isolate correctly, the planner produced a valid
  2-page roadmap PDF (via the lexical fallback, with no ML deps installed), the run recorded
  to `job_runs`, and state keys (`last_weekly_pipeline`, `events_to_promote`,
  `latest_roadmap_pdf`) were set.
