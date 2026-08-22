#!/usr/bin/env python3
"""Command-line operations for the platform.

    python scripts/manage.py init            # create the database and ingest data/raw
    python scripts/manage.py crawl --mode incremental --max-pages 500
    python scripts/manage.py resume          # continue an interrupted crawl
    python scripts/manage.py retry-failed    # re-attempt URLs that failed
    python scripts/manage.py verify          # coverage: sitemap vs what was stored
    python scripts/manage.py prune-external  # remove anything stored from other hosts
    python scripts/manage.py repair          # fix mojibake and author pollution in place
    python scripts/manage.py doctor          # DNS / TCP / HTTP diagnostics
    python scripts/manage.py ingest-calendar
    python scripts/manage.py ingest-linkedin
    python scripts/manage.py build-kb         # chunk, embed and export
    python scripts/manage.py news             # refresh all sources and correlate
    python scripts/manage.py sources          # list configured ingestion sources
    python scripts/manage.py gaps             # coverage-gap analysis vs the mission
    python scripts/manage.py plan             # build this week's plan
    python scripts/manage.py priorities       # compute today's priorities and checklist
    python scripts/manage.py schedule         # run the scheduler in the foreground
    python scripts/manage.py status
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from database import db  # noqa: E402
from utils.logging_utils import get_logger  # noqa: E402

log = get_logger("manage")


def show(payload) -> None:
    print(json.dumps(payload, indent=2, default=str))


def command_init(args) -> None:
    from ingest.calendar_ingest import ingest_events
    from ingest.linkedin_ingest import ingest_linkedin
    from knowledge_base.builder import build_embeddings, rebuild_chunks

    db.init_db()
    result = {"calendar": ingest_events(), "linkedin": ingest_linkedin()}
    result["chunks"] = rebuild_chunks()
    result["embeddings"] = build_embeddings(force=True)
    show(result)


def command_crawl(args) -> None:
    from crawler.crawler import crawl_site

    def report(update):
        if update["seen"] % 25 == 0:
            print(
                f"  {update['seen']:>5} seen · {update['new']} new · {update['changed']} changed · "
                f"{update['failed']} failed · {update['pdfs']} PDFs",
                flush=True,
            )

    result = crawl_site(
        mode=args.mode,
        max_pages=args.max_pages,
        progress=report if not args.quiet else None,
        resume=not args.no_resume,
    )
    show(result)
    if result.get("queued_remaining"):
        print(f"\n{result['queued_remaining']} URL(s) still queued. Run: python scripts/manage.py resume")


def command_resume(args) -> None:
    from crawler.crawler import resume_crawl

    show(resume_crawl(max_pages=args.max_pages))


def command_retry_failed(args) -> None:
    from crawler.crawler import retry_failed

    show(retry_failed(max_pages=args.max_pages))


def command_verify(args) -> None:
    from crawler.crawler import coverage_report

    report = coverage_report()
    show({key: value for key, value in report.items() if key != "not_stored"})
    if report["not_stored"]:
        print("\nURLs wanted but not stored:")
        for row in report["not_stored"][:50]:
            print(f"  [{row['state']:>7}] {row['url']}  ({row['last_error'] or 'no error recorded'})")
    else:
        print("\nEvery URL the crawler wanted was stored.")


def command_doctor(args) -> None:
    """Check the network path a crawl depends on, and the state of every engine."""
    from crawler.fetcher import Fetcher
    from knowledge_base.builder import kb_status
    from llm import groq_client

    fetcher = Fetcher(delay=0.0, max_retries=2)
    network = fetcher.diagnose(args.url)
    fetcher.close()

    status = kb_status()
    show(
        {
            "scope": {"site_root": _site_root(), "allowed_hosts": sorted(_allowed())},
            "network": network,
            "knowledge_base": status,
            "groq": {"configured": groq_client.available(), "model": settings_model()},
            "database": str(_db_path()),
            "tables": db.table_counts(),
        }
    )

    dns_ok = bool(network.get("dns", {}).get("ok"))
    http_ok = bool(network.get("http", {}).get("ok"))
    print("")
    if not dns_ok:
        print("DNS did not resolve. The crawler cannot run until the resolver answers.")
        print("Try: flush the DNS cache, switch resolver (1.1.1.1 or 8.8.8.8), or disable a VPN.")
    elif not http_ok:
        print("DNS resolves but the site did not answer. A firewall, proxy or WAF may be blocking the crawler.")
    else:
        print("Network path is healthy: DNS, TCP and HTTP all succeeded.")
    if status["degraded_embeddings"]:
        print("Embeddings are using the lexical fallback. Install sentence-transformers and rebuild for semantic retrieval.")


def command_prune_external(args) -> None:
    from crawler.crawler import prune_external

    report = prune_external(dry_run=args.dry_run)
    show(report)
    if args.dry_run and report.get("would_remove_pages"):
        print("\nRe-run without --dry-run to remove these, then: python scripts/manage.py build-kb")
    elif report.get("removed_documents"):
        print("\nNow run: python scripts/manage.py build-kb")


def command_repair(args) -> None:
    from scripts.repair_data import repair

    show(repair(dry_run=args.dry_run))
    if not args.dry_run:
        print("\nIf chunk text changed, run: python scripts/manage.py build-kb")


def command_dedupe(args) -> None:
    from ingest.linkedin_ingest import deduplicate_posts

    show(deduplicate_posts())


def command_reset(args) -> None:
    """Delete the database and the vector index, leaving data/raw untouched."""
    from config.settings import settings

    if not args.yes:
        print("This removes the database and the vector index. Re-run with --yes to confirm.")
        return
    db.close_connection()
    removed = []
    for path in [settings.db_path, settings.db_path.with_suffix(".sqlite3-wal"), settings.db_path.with_suffix(".sqlite3-shm")]:
        if Path(path).exists():
            Path(path).unlink()
            removed.append(str(path))
    for path in settings.vector_dir.glob("kb.*"):
        path.unlink()
        removed.append(str(path))
    db.init_db()
    show({"removed": removed, "status": "database recreated, empty"})


def _site_root() -> str:
    from config.settings import settings

    return settings.site_root


def _allowed():
    from crawler.crawler import _allowed_hosts
    from crawler.extractor import normalise_url

    return _allowed_hosts(normalise_url(_site_root()))


def settings_model() -> str:
    from config.settings import settings

    return settings.groq_model


def _db_path():
    from config.settings import settings

    return settings.db_path


def command_ingest_calendar(args) -> None:
    from ingest.calendar_ingest import ingest_events

    show(ingest_events())


def command_ingest_linkedin(args) -> None:
    from ingest.linkedin_ingest import ingest_linkedin

    show(ingest_linkedin())


def command_ingest_opeds(args) -> None:
    from ingest.opeds_ingest import ingest_opeds

    show(ingest_opeds())


def command_sync_calendar(args) -> None:
    from ingest.gcal_source import sync_calendar

    show(sync_calendar(force_full=args.full))


def command_calendar_status(args) -> None:
    from ingest.gcal_source import calendar_status

    show(calendar_status())


def command_build_kb(args) -> None:
    from knowledge_base.builder import rebuild_all

    show(rebuild_all(provider=args.provider))


def command_news(args) -> None:
    from news.correlate import correlate_recent_news
    from news.ingest import refresh_news

    show({"news": refresh_news(), "correlations": correlate_recent_news()})


def command_sources(args) -> None:
    from news.sources import load_source_specs

    specs = load_source_specs()
    if args.write_catalogue:
        from news.sources.registry import write_default_catalogue

        path = write_default_catalogue()
        print(f"Wrote editable catalogue to {path}")
        return
    if getattr(args, "validate", False):
        from news.sources.registry import apply_validation, validate_sources, write_validation_report

        print(f"Validating {len(specs)} source(s) — one fetch each. This may take a minute…\n")
        report = validate_sources(specs)
        ok = sum(1 for r in report if r["status"] == "ok")
        for row in sorted(report, key=lambda r: (r["status"] != "ok", r["name"])):
            marker = {"ok": "OK  ", "empty": "EMPTY", "error": "FAIL", "unknown-type": "????"}.get(row["status"], "??")
            flags = []
            if row.get("redirect"):
                flags.append("redirect")
            if row.get("duplicate_of"):
                flags.append(f"dup:{row['duplicate_of']}")
            extra = (" — " + ", ".join(flags)) if flags else (f" — {row.get('error') or row.get('note') or ''}".rstrip(" —"))
            print(f"  [{marker:5}] {row['name']:26} items={row['items']:<4} trust={row['trust_tier']:<11}{extra}")
        report_path = write_validation_report(report)
        print(f"\n{ok}/{len(report)} feed(s) returned items. Report written to {report_path}.")
        if getattr(args, "apply", False):
            path = apply_validation(report)
            print(f"Applied: working feeds enabled, failing feeds disabled → {path}")
        else:
            print("Re-run with --apply to enable working feeds and disable failing ones.")
        return
    print(f"{len(specs)} source(s) configured:\n")
    for spec in sorted(specs, key=lambda s: (not s.enabled, s.type, s.name)):
        state = "on " if spec.enabled else "off"
        print(f"  [{state}] {spec.name:26} {spec.type:16} {spec.source_type:12} trust={spec.trust_tier}")


def command_gaps(args) -> None:
    from news.gap_analysis import gap_report

    report = gap_report(min_external=args.min_external)
    print(f"Mission: {report['mission']}\n")
    print(f"Themes analysed: {report['themes_analysed']}   Bands: {report['bands']}\n")
    for gap in report["gaps"][: args.limit]:
        print(f"  [{gap['band']:14}] {gap['theme']:24} gap={gap['gap_score']:.2f}  "
              f"external={gap['external_items']:>3}  internal={gap['internal_documents']:>3}  "
              f"mission={gap['mission_priority']}")
        print(f"      {gap['rationale']}")


def command_plan(args) -> None:
    from planner.weekly_planner import build_week_plan

    plan = build_week_plan(use_llm=args.llm)
    for day in plan["days"]:
        print(f"\n{day['day']} · {day['date']}")
        if not day["items"]:
            print(f"  {day['note']}")
        for item in day["items"]:
            print(f"  - [{item['priority']}] {item['content_type']}: {item['topic']}")
            print(f"      reason: {item['reason']}")


def command_priorities(args) -> None:
    from planner.checklist import generate_checklist
    from planner.priority_engine import compute_priorities

    priorities = compute_priorities()
    checklist = generate_checklist()
    for item in priorities:
        print(f"[{item['band']:8}] {item['score']:>5}  {item['title']}")
    print(f"\nChecklist items for today: {len(checklist)}")


def command_weekly_run(args) -> None:
    from planner.weekly_pipeline import run_weekly_pipeline

    skip = [s.strip() for s in (getattr(args, "skip", "") or "").split(",") if s.strip()]

    def _progress(stage: str, status: str) -> None:
        print(f"  [{status:>7}] {stage}")

    print("Running the weekly content pipeline...")
    summary = run_weekly_pipeline(use_llm=getattr(args, "llm", False), skip=skip, progress=_progress)
    print(f"\nOverall: {summary['status']} in {summary['seconds']}s")
    if summary["failed_stages"]:
        print(f"Failed stages: {', '.join(summary['failed_stages'])}")
    planner = summary.get("stages", {}).get("planner", {}).get("result", {})
    if planner.get("pdf"):
        print(f"Roadmap PDF: {planner['pdf']}")
    show(summary)


def command_schedule(args) -> None:
    from crawler.scheduler import start_scheduler

    start_scheduler(block=True)


def command_status(args) -> None:
    from knowledge_base.builder import kb_status

    show(
        {
            "tables": db.table_counts(),
            "knowledge_base": kb_status(),
            "last_crawl": db.get_state("last_crawl", None),
            "last_news_refresh": db.get_state("last_news_refresh", None),
            "last_priority_run": db.get_state("last_priority_run", None),
        }
    )


def command_ask(args) -> None:
    from rag.pipeline import answer_question

    result = answer_question(args.question)
    print(result.answer)
    print("\nCitations:")
    for citation in result.citations:
        print(f"  [{citation.get('marker', '')}] {citation['title']} ({citation['source_type']}) score={citation['score']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Takshashila Content Intelligence Platform")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init").set_defaults(func=command_init)

    crawl = sub.add_parser("crawl")
    crawl.add_argument("--mode", choices=["full", "incremental"], default="incremental")
    crawl.add_argument("--max-pages", type=int, default=None)
    crawl.add_argument("--no-resume", action="store_true", help="ignore any saved queue and start again")
    crawl.add_argument("--quiet", action="store_true")
    crawl.set_defaults(func=command_crawl)

    resume = sub.add_parser("resume")
    resume.add_argument("--max-pages", type=int, default=None)
    resume.set_defaults(func=command_resume)

    retry = sub.add_parser("retry-failed")
    retry.add_argument("--max-pages", type=int, default=None)
    retry.set_defaults(func=command_retry_failed)

    sub.add_parser("verify").set_defaults(func=command_verify)

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--url", default=None)
    doctor.set_defaults(func=command_doctor)

    prune = sub.add_parser("prune-external")
    prune.add_argument("--dry-run", action="store_true")
    prune.set_defaults(func=command_prune_external)

    repair = sub.add_parser("repair")
    repair.add_argument("--dry-run", action="store_true")
    repair.set_defaults(func=command_repair)

    sub.add_parser("dedupe").set_defaults(func=command_dedupe)

    reset = sub.add_parser("reset")
    reset.add_argument("--yes", action="store_true")
    reset.set_defaults(func=command_reset)

    sub.add_parser("ingest-calendar").set_defaults(func=command_ingest_calendar)
    sub.add_parser("ingest-linkedin").set_defaults(func=command_ingest_linkedin)
    sub.add_parser("ingest-opeds").set_defaults(func=command_ingest_opeds)

    sync_cal = sub.add_parser("sync-calendar")
    sync_cal.add_argument("--full", action="store_true", help="force a full sync, ignoring the stored sync token")
    sync_cal.set_defaults(func=command_sync_calendar)

    sub.add_parser("calendar-status").set_defaults(func=command_calendar_status)

    build = sub.add_parser("build-kb")
    build.add_argument("--provider", default=None)
    build.set_defaults(func=command_build_kb)

    sub.add_parser("news").set_defaults(func=command_news)

    sources = sub.add_parser("sources")
    sources.add_argument("--write-catalogue", action="store_true", help="write the default source list to data/sources.json for editing")
    sources.add_argument("--validate", action="store_true", help="live-check every feed and report which are reachable")
    sources.add_argument("--apply", action="store_true", help="with --validate, persist: enable working feeds, disable failing ones")
    sources.set_defaults(func=command_sources)

    gaps = sub.add_parser("gaps")
    gaps.add_argument("--min-external", type=int, default=2)
    gaps.add_argument("--limit", type=int, default=20)
    gaps.set_defaults(func=command_gaps)

    plan = sub.add_parser("plan")
    plan.add_argument("--llm", action="store_true")
    plan.set_defaults(func=command_plan)

    # The whole Monday pipeline in one command. This is what an external scheduler
    # (Railway cron, GitHub Actions, systemd timer) invokes so the roadmap regenerates
    # even where an in-process scheduler cannot stay alive (e.g. Streamlit Cloud sleeps).
    weekly = sub.add_parser("weekly-run", help="Run the full weekly content pipeline now")
    weekly.add_argument("--llm", action="store_true", help="polish roadmap prose with the LLM")
    weekly.add_argument("--skip", default="", help="comma-separated stages to skip, e.g. crawl")
    weekly.set_defaults(func=command_weekly_run)
    # Alias.
    run_all = sub.add_parser("run-all", help="Alias for weekly-run")
    run_all.add_argument("--llm", action="store_true")
    run_all.add_argument("--skip", default="")
    run_all.set_defaults(func=command_weekly_run)

    sub.add_parser("priorities").set_defaults(func=command_priorities)
    sub.add_parser("schedule").set_defaults(func=command_schedule)
    sub.add_parser("status").set_defaults(func=command_status)

    ask = sub.add_parser("ask")
    ask.add_argument("question")
    ask.set_defaults(func=command_ask)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
