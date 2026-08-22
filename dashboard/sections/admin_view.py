"""Admin: crawler, automation, configuration and health."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from config.settings import settings
from crawler.crawler import (
    coverage_report,
    crawl_site,
    prune_external,
    recent_errors,
    recent_runs,
    resume_crawl,
    retry_failed,
)
from crawler.scheduler import last_runs, run_job, scheduler_status, start_scheduler
from dashboard import components as ui
from dashboard.theme import page_header
from database import db
from ingest.calendar_ingest import ingest_events
from crawler.fetcher import Fetcher
from ingest.linkedin_ingest import deduplicate_posts, ingest_linkedin
from knowledge_base.builder import build_embeddings, export_knowledge_base, kb_status, rebuild_chunks
from llm import groq_client
from utils.dates import humanise


def render() -> None:
    page_header("Admin", "Crawler · automation · configuration", "Operational controls and the health of every engine.")

    tabs = st.tabs(["Crawler", "Automation", "Ingestion", "Health", "Configuration"])

    with tabs[0]:
        ui.eyebrow("Website crawler")
        st.markdown(f"Target: `{settings.site_root}`")
        ui.data_quality_note(
            "The crawler respects robots.txt, spaces requests by the configured delay, follows sitemaps where they "
            "are advertised, and re-crawls incrementally by comparing content hashes. It stays on this host: PDFs "
            "cited from other sites are recorded as references rather than downloaded, so the knowledge base holds "
            "the institution's own material and not third-party reports."
        )
        site_documents = int(
            db.scalar("SELECT COUNT(*) FROM documents WHERE source_type IN ('website','pdf')")
        )
        queued = int(db.scalar("SELECT COUNT(*) FROM crawl_frontier WHERE state = 'queued'"))
        failed = int(db.scalar("SELECT COUNT(*) FROM crawl_frontier WHERE state = 'failed'"))
        ui.kpi_row(
            [
                {"label": "Pages stored", "value": f"{int(db.scalar('SELECT COUNT(*) FROM pages')):,}", "context": "HTML and PDF records"},
                {"label": "Queued", "value": f"{queued:,}", "context": "still to fetch; the queue survives a restart"},
                {"label": "Failed", "value": f"{failed:,}", "context": "eligible for another attempt"},
                {"label": "Site documents", "value": f"{site_documents:,}", "context": "in the knowledge base"},
            ]
        )

        columns = st.columns([1, 1, 1, 2])
        with columns[0]:
            mode = st.selectbox("Mode", ["incremental", "full"])
        with columns[1]:
            max_pages = st.number_input("Page limit", min_value=10, max_value=20000, value=settings.crawl_max_pages, step=50)
        with columns[2]:
            start = st.button("Run crawl →")

        report = coverage_report()
        if report["off_site_pages_stored"]:
            st.warning(
                f"{report['off_site_pages_stored']} page(s) from {len(report['off_site_hosts'])} other host(s) are "
                "stored from an earlier crawl. They are not Takshashila material and distort every count and answer "
                "drawn from the knowledge base."
            )
            st.caption("Hosts: " + ", ".join(report["off_site_hosts"]))
            if st.button("Remove off-site material →"):
                with st.spinner("Pruning…"):
                    outcome = prune_external()
                st.success(f"Removed {outcome['removed_pages']} page(s) and {outcome['removed_documents']} document(s)")
                st.caption("Re-chunk and rebuild embeddings from the Ingestion tab so the vector index matches.")

        recovery = st.columns([1, 1, 1, 2])
        with recovery[0]:
            resume_clicked = st.button("Resume queue →", disabled=queued == 0)
        with recovery[1]:
            retry_clicked = st.button("Retry failed →", disabled=failed == 0)
        with recovery[2]:
            verify_clicked = st.button("Verify coverage →")

        if resume_clicked:
            with st.spinner("Continuing where the last crawl stopped…"):
                result = resume_crawl(max_pages=int(max_pages))
            st.success(f"Resumed: {result['seen']} fetched, {result['queued_remaining']} still queued")
        if retry_clicked:
            with st.spinner("Re-attempting the URLs that failed…"):
                result = retry_failed(max_pages=int(max_pages))
            st.success(f"{result['retried_ok']} recovered, {result['failed']} still failing")
        if verify_clicked:
            report = coverage_report()  # noqa: F841 - refreshed for display below
            ui.definition_table(
                [
                    ("Pages stored", report["stored_pages"]),
                    ("PDFs stored", report["stored_pdfs"]),
                    ("Documents from the site", report["documents_from_site"]),
                    ("Thin or empty pages", report["thin_or_empty_pages"]),
                    ("URLs reported gone by the site", report["gone_urls"]),
                    ("Wanted but not stored", report["not_stored_count"]),
                    ("Off-site pages stored", report["off_site_pages_stored"]),
                ]
            )
            if report["pages_by_content_type"]:
                st.dataframe(
                    pd.DataFrame(sorted(report["pages_by_content_type"].items()), columns=["content type", "pages"]),
                    hide_index=True,
                    width="stretch",
                )
            if report["not_stored"]:
                st.markdown("**URLs the crawler wanted but did not store**")
                st.dataframe(pd.DataFrame(report["not_stored"]), hide_index=True, width="stretch")
            else:
                st.caption("Every URL the crawler wanted was stored.")

        if start:
            placeholder = st.empty()
            progress_state = {"count": 0}

            def report(update):
                progress_state["count"] += 1
                if progress_state["count"] % 5 == 0:
                    placeholder.markdown(
                        f"<div class='tk-muted'>{update['seen']} seen · {update['new']} new · "
                        f"{update['changed']} changed · {update['failed']} failed<br>{update['message'][:120]}</div>",
                        unsafe_allow_html=True,
                    )

            with st.spinner("Crawling…"):
                result = crawl_site(mode=mode, max_pages=int(max_pages), progress=report)
            st.success(
                f"Run {result['run_id']}: {result['seen']} pages seen, {result['new']} new, "
                f"{result['changed']} changed, {result['pdfs']} PDFs, {result['failed']} failed"
            )
            st.caption("Re-chunk and rebuild embeddings afterwards so retrieval reflects the new pages.")

        ui.rule()
        ui.eyebrow("Recent runs")
        runs = recent_runs(10)
        if runs:
            st.dataframe(pd.DataFrame(runs), hide_index=True, width="stretch")
        else:
            ui.empty_state("No crawl has been run from this installation.")

        ui.eyebrow("Recent errors")
        errors = recent_errors(30)
        if errors:
            st.dataframe(pd.DataFrame(errors)[["occurred_at", "url", "error"]], hide_index=True, width="stretch")
        else:
            st.markdown("<div class='tk-muted'>No crawl errors recorded.</div>", unsafe_allow_html=True)

    with tabs[1]:
        ui.eyebrow("Scheduled jobs")
        status = scheduler_status()
        _weekly_label = "Weekly pipeline" if settings.weekly_pipeline_enabled else "Weekly crawl"
        ui.definition_table(
            [
                ("Scheduler", "running" if status["running"] else "not running in this process"),
                ("Started", humanise(status.get("started_at"), "%d %b %Y, %H:%M")),
                (_weekly_label, f"{settings.crawl_schedule_day} {settings.crawl_schedule_hour:02d}:{settings.crawl_schedule_minute:02d} {settings.timezone}"),
                ("Daily news", f"07:30 {settings.timezone}"),
                ("Daily analytics", f"08:00 {settings.timezone}"),
            ]
        )
        if status["jobs"]:
            st.dataframe(pd.DataFrame(status["jobs"]), hide_index=True, width="stretch")

        # The weekly pipeline is the marketing team's headline action: crawl → calendar →
        # LinkedIn → news+correlate → gaps → planner+PDF, with a live per-stage read-out.
        st.markdown("**Run the full weekly pipeline** — regenerates this week's roadmap end to end.")
        wp_cols = st.columns([1, 3])
        with wp_cols[0]:
            run_weekly = st.button("Run weekly pipeline →", type="primary")
        with wp_cols[1]:
            last_wp = db.get_state("last_weekly_pipeline", None)
            if isinstance(last_wp, dict):
                st.caption(
                    f"Last run: {humanise(last_wp.get('finished_at'), '%d %b %Y, %H:%M')} · "
                    f"{last_wp.get('status', 'unknown')}"
                    + (f" · failed: {', '.join(last_wp['failed_stages'])}" if last_wp.get("failed_stages") else "")
                )
        if run_weekly:
            from planner.weekly_pipeline import run_weekly_pipeline

            log_area = st.empty()
            lines: list = []

            def _progress(stage: str, state: str) -> None:
                icon = {"start": "…", "ok": "✓", "failed": "✗", "skipped": "–"}.get(state, "•")
                lines.append(f"{icon} {stage} — {state}")
                log_area.code("\n".join(lines))

            with st.spinner("Running the weekly pipeline…"):
                summary = run_weekly_pipeline(
                    use_llm=settings.weekly_pipeline_use_llm, progress=_progress
                )
            if summary["status"] == "success":
                st.success(f"Weekly pipeline finished in {summary['seconds']}s")
            elif summary["status"] == "partial":
                st.warning(f"Finished with issues in {summary['seconds']}s — failed: {', '.join(summary['failed_stages'])}")
            else:
                st.error("Weekly pipeline failed — see the per-stage detail below")
            st.json(summary)

        ui.rule()
        columns = st.columns([1, 1, 1, 2])
        with columns[0]:
            if st.button("Start scheduler →"):
                start_scheduler()
                st.rerun()
        with columns[1]:
            job = st.selectbox("Run now", ["weekly_pipeline", "weekly_crawl", "daily_news", "daily_analytics"], label_visibility="collapsed")
        with columns[2]:
            if st.button("Run job →"):
                with st.spinner(f"Running {job}…"):
                    result = run_job(job)
                st.success(f"{job} finished")
                st.json(result)

        ui.rule()
        ui.eyebrow("Job history")
        history = last_runs(20)
        if history:
            st.dataframe(pd.DataFrame(history)[["job_name", "started_at", "finished_at", "status", "detail"]], hide_index=True, width="stretch")
        else:
            ui.empty_state("No jobs have run yet.")
        st.caption(
            "For a server deployment, run the scheduler as its own process: `python -m crawler.scheduler`. "
            "Inside Streamlit, set TCIP_START_SCHEDULER=true to start it with the app."
        )

    with tabs[2]:
        ui.eyebrow("Ingestion sources")
        from news.sources import load_source_specs

        specs = load_source_specs()
        st.caption(f"{sum(1 for spec in specs if spec.enabled)} of {len(specs)} sources enabled, across RSS, arXiv, GitHub releases, REST and news APIs.")
        st.dataframe(
            pd.DataFrame([
                {"source": spec.label, "type": spec.type, "kind": spec.source_type, "trust": spec.trust_tier, "enabled": spec.enabled}
                for spec in specs
            ]),
            hide_index=True,
            width="stretch",
        )
        st.caption("Edit data/sources.json to add or disable sources; run `python scripts/manage.py sources --write-catalogue` to create it.")

        ui.rule()
        ui.eyebrow("Source files")
        files = sorted(settings.raw_dir.glob("*"))
        if files:
            st.dataframe(
                pd.DataFrame([{"file": path.name, "size_kb": round(path.stat().st_size / 1024, 1)} for path in files]),
                hide_index=True,
                width="stretch",
            )
        else:
            ui.empty_state(f"No files in {settings.raw_dir}.")

        uploaded = st.file_uploader(
            "Add an export (calendar .jsonl/.csv/.ics, LinkedIn .xlsx/.csv)",
            type=["jsonl", "csv", "ics", "xlsx", "json"],
            accept_multiple_files=True,
        )
        if uploaded:
            for item in uploaded:
                target = settings.raw_dir / item.name
                target.write_bytes(item.getbuffer())
            st.success(f"Saved {len(uploaded)} file(s) to {settings.raw_dir}")

        ui.rule()
        ui.eyebrow("Google Calendar sync")
        from ingest.gcal_source import calendar_status

        cal = calendar_status()
        if not cal["enabled"]:
            st.caption(
                "Calendar sync is off. Set GCAL_ENABLED=true, GCAL_CALENDAR_ID and GCAL_CREDENTIALS_FILE "
                "in .env to turn it on. The uploaded calendar export can still be ingested from a file above."
            )
        ui.kpi_row(
            [
                {"label": "Events indexed", "value": f"{cal['events_indexed']:,}", "context": "in the knowledge base"},
                {"label": "Upcoming events", "value": f"{cal['upcoming_events']:,}", "context": "from now forward"},
                {"label": "Last sync", "value": (cal["last_sync"] or "never")[:16].replace("T", " "), "context": "service-account pull"},
                {"label": "Sync state", "value": "incremental" if cal["has_sync_token"] else "full next", "context": "token stored" if cal["has_sync_token"] else "no token yet"},
            ]
        )
        ui.definition_table(
            [
                ("Enabled", "yes" if cal["enabled"] else "no"),
                ("Calendar ID", cal["calendar_id"]),
                ("Credentials present", "yes" if cal["credentials_present"] else "no — set GCAL_CREDENTIALS_FILE"),
                ("Total events", f"{cal['total_events']:,}"),
            ]
        )
        if cal["last_error"]:
            st.error(f"Last sync error: {cal['last_error'].get('detail')}")
        sync_columns = st.columns([1, 1, 3])
        with sync_columns[0]:
            if st.button("Sync calendar now →", disabled=not cal["configured"]):
                from ingest.gcal_source import sync_calendar

                with st.spinner("Syncing from Google Calendar…"):
                    result = sync_calendar()
                    if result.get("new_or_updated") or result.get("deleted"):
                        rebuild_chunks(source_types=["calendar"])
                        build_embeddings()
                st.json(result)
        with sync_columns[1]:
            if st.button("Full re-sync →", disabled=not cal["configured"]):
                from ingest.gcal_source import sync_calendar

                with st.spinner("Full calendar sync…"):
                    result = sync_calendar(force_full=True)
                    rebuild_chunks(source_types=["calendar"])
                    build_embeddings()
                st.json(result)

        ui.rule()
        columns = st.columns(4)
        with columns[0]:
            if st.button("Ingest calendar →"):
                st.json(ingest_events())
        with columns[1]:
            if st.button("Ingest LinkedIn →"):
                st.json(ingest_linkedin())
        with columns[2]:
            if st.button("Re-chunk →"):
                st.json(rebuild_chunks())
        with columns[3]:
            if st.button("Rebuild vectors →"):
                st.json(build_embeddings(force=True))

        ui.rule()
        columns = st.columns([1, 1, 3])
        with columns[0]:
            if st.button("Export knowledge base →"):
                st.json(export_knowledge_base())
        with columns[1]:
            if st.button("De-duplicate posts →"):
                st.json(deduplicate_posts())

    with tabs[3]:
        ui.eyebrow("Engines")
        status = kb_status()
        ui.definition_table(
            [
                ("Database", str(settings.db_path)),
                ("Documents / chunks / vectors", f"{status['documents']:,} / {status['chunks']:,} / {status['vectors']:,}"),
                ("Vector back-end", status["vector_backend"]),
                ("Embedding model", status["embedding_model"] or "not built"),
                ("Embedding quality", "lexical fallback" if status["degraded_embeddings"] else "semantic model"),
                ("Last embedding build", humanise(status["last_build"], "%d %b %Y, %H:%M")),
                ("Last crawl", humanise((db.get_state("last_crawl", {}) or {}).get("finished_at"), "%d %b %Y, %H:%M")),
                ("Last news refresh", humanise(db.get_state("last_news_refresh"), "%d %b %Y, %H:%M")),
                ("Last correlation", humanise(db.get_state("last_correlation_run"), "%d %b %Y, %H:%M")),
            ]
        )
        columns = st.columns([1, 1, 3])
        with columns[0]:
            if st.button("Check the language model →"):
                with st.spinner("Calling Groq…"):
                    st.json(groq_client.health())
        with columns[1]:
            if st.button("Run network diagnostics →"):
                with st.spinner("Checking DNS, TCP and HTTP…"):
                    fetcher = Fetcher(delay=0.0, max_retries=2)
                    report = fetcher.diagnose()
                    fetcher.close()
                st.json(report)
                if not report["dns"]["ok"]:
                    st.error(
                        "DNS did not resolve. A crawl cannot run until the resolver answers: flush the DNS "
                        "cache, switch resolver (1.1.1.1 or 8.8.8.8), or disable a VPN."
                    )
                elif not report["http"]["ok"]:
                    st.warning("DNS resolves but the site did not answer. A firewall, proxy or WAF may be blocking the crawler.")
                else:
                    st.success("DNS, TCP and HTTP all succeeded.")

        ui.rule()
        ui.eyebrow("Table counts")
        st.dataframe(
            pd.DataFrame(sorted(db.table_counts().items()), columns=["table", "rows"]),
            hide_index=True,
            width="stretch",
        )

    with tabs[4]:
        ui.eyebrow("Effective configuration")
        ui.definition_table(
            [
                ("Site root", settings.site_root),
                ("Crawl scope", ", ".join(settings.crawl_allowed_hosts) or "the site root's host only"),
                ("Download PDFs hosted elsewhere", settings.crawl_external_pdfs),
                ("Crawl delay", f"{settings.crawl_delay_seconds}s"),
                ("Crawl page limit", settings.crawl_max_pages),
                ("Respect robots.txt", settings.crawl_respect_robots),
                ("Playwright rendering", settings.crawl_use_playwright),
                ("Embedding provider", settings.embedding_provider),
                ("Embedding model", settings.embedding_model),
                ("Groq model", settings.groq_model),
                ("Groq key", "configured" if settings.groq_api_key else "not configured"),
                ("NewsAPI key", "configured" if settings.news_api_key else "not configured"),
                ("Ingestion sources", len(__import__("news.sources", fromlist=["load_source_specs"]).load_source_specs())),
                ("Retrieval top-k", settings.retrieval_top_k),
                ("Hybrid weight (dense)", settings.hybrid_alpha),
                ("Timezone", settings.timezone),
            ]
        )
        st.caption("Values come from environment variables and .env; edit that file and restart to change them.")
