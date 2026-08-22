"""Central configuration. Every value is overridable through environment variables (.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

try:  # python-dotenv is optional at runtime but recommended
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover - dotenv missing is non-fatal
    pass

ROOT = Path(__file__).resolve().parent.parent


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


def _env_bool(key: str, default: bool) -> bool:
    val = _env(key, str(default)).lower()
    return val in {"1", "true", "yes", "on"}


def _env_list(key: str, default: str) -> List[str]:
    raw = _env(key, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_json(key: str, default):
    """Parse a JSON object/array from an env var, falling back to `default` on any error.

    Used for values that are naturally a mapping (source-tier weights, correlation factor
    weights) so the whole table can be overridden from the environment without a code change
    — the weighting stays transparent and configurable rather than hardcoded.
    """
    import json

    raw = _env(key, "")
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


@dataclass
class Settings:
    # --- paths -------------------------------------------------------------
    root: Path = ROOT
    data_dir: Path = field(default_factory=lambda: ROOT / "data")
    raw_dir: Path = field(default_factory=lambda: ROOT / "data" / "raw")
    kb_dir: Path = field(default_factory=lambda: ROOT / "data" / "knowledge_base")
    vector_dir: Path = field(default_factory=lambda: ROOT / "data" / "vector_db")
    doc_dir: Path = field(default_factory=lambda: ROOT / "data" / "documents")
    log_dir: Path = field(default_factory=lambda: ROOT / "logs")
    assets_dir: Path = field(default_factory=lambda: ROOT / "assets")
    # Where the weekly pipeline persists each week's branded roadmap PDF (dated files plus
    # a stable roadmap_latest.pdf pointer), so a fresh roadmap is on disk for the dashboard
    # and for anyone downloading it without opening Streamlit.
    roadmaps_dir: Path = field(default_factory=lambda: ROOT / "data" / "roadmaps")

    # --- database ----------------------------------------------------------
    db_path: Path = field(default_factory=lambda: Path(_env("TCIP_DB_PATH", str(ROOT / "data" / "tcip.sqlite3"))))

    # --- crawler -----------------------------------------------------------
    site_root: str = field(default_factory=lambda: _env("SITE_ROOT", "https://takshashila.org.in/"))
    crawl_user_agent: str = field(
        default_factory=lambda: _env(
            "CRAWL_USER_AGENT",
            "TakshashilaContentIntelligenceBot/1.0 (+https://takshashila.org.in; internal research tool)",
        )
    )
    crawl_max_pages: int = field(default_factory=lambda: _env_int("CRAWL_MAX_PAGES", 3000))
    crawl_delay_seconds: float = field(default_factory=lambda: _env_float("CRAWL_DELAY_SECONDS", 1.0))
    crawl_timeout: int = field(default_factory=lambda: _env_int("CRAWL_TIMEOUT", 30))
    crawl_max_retries: int = field(default_factory=lambda: _env_int("CRAWL_MAX_RETRIES", 3))
    crawl_use_playwright: bool = field(default_factory=lambda: _env_bool("CRAWL_USE_PLAYWRIGHT", False))
    crawl_fetch_pdfs: bool = field(default_factory=lambda: _env_bool("CRAWL_FETCH_PDFS", True))
    crawl_respect_robots: bool = field(default_factory=lambda: _env_bool("CRAWL_RESPECT_ROBOTS", True))
    # Networking resilience. Windows in particular drops long-lived keep-alive sockets
    # (WinError 10054) and its resolver can fail transiently (WinError 11001); these
    # settings control how patiently the fetcher waits rather than burning the queue.
    crawl_dns_retries: int = field(default_factory=lambda: _env_int("CRAWL_DNS_RETRIES", 6))
    crawl_backoff_base: float = field(default_factory=lambda: _env_float("CRAWL_BACKOFF_BASE", 3.0))
    crawl_backoff_max: float = field(default_factory=lambda: _env_float("CRAWL_BACKOFF_MAX", 60.0))
    crawl_recycle_after: int = field(default_factory=lambda: _env_int("CRAWL_RECYCLE_AFTER", 100))
    crawl_circuit_threshold: int = field(default_factory=lambda: _env_int("CRAWL_CIRCUIT_THRESHOLD", 8))
    crawl_circuit_cooldown: float = field(default_factory=lambda: _env_float("CRAWL_CIRCUIT_COOLDOWN", 90.0))
    crawl_abort_after_minutes: float = field(default_factory=lambda: _env_float("CRAWL_ABORT_AFTER_MINUTES", 15.0))
    crawl_retry_passes: int = field(default_factory=lambda: _env_int("CRAWL_RETRY_PASSES", 2))
    crawl_resume: bool = field(default_factory=lambda: _env_bool("CRAWL_RESUME", True))
    crawl_min_words: int = field(default_factory=lambda: _env_int("CRAWL_MIN_WORDS", 25))
    crawl_extra_sitemaps: List[str] = field(default_factory=lambda: _env_list("CRAWL_EXTRA_SITEMAPS", ""))
    # Scope. The crawler stays on the site root's host unless told otherwise. Linked PDFs
    # hosted elsewhere (a World Bank report cited in a blog post, say) are recorded as
    # references but not downloaded: they are somebody else's publication, they are not
    # Takshashila's research, and following them turns a site crawl into a web crawl.
    crawl_allowed_hosts: List[str] = field(default_factory=lambda: _env_list("CRAWL_ALLOWED_HOSTS", ""))
    crawl_external_pdfs: bool = field(default_factory=lambda: _env_bool("CRAWL_EXTERNAL_PDFS", False))
    # The weekly run now defaults to Monday 06:00 Asia/Kolkata so the marketing team
    # arrives to a freshly regenerated roadmap. It drives the unified weekly *pipeline*
    # (crawl → calendar → LinkedIn → news+correlate → gaps → planner+PDF), not just the
    # crawl. All three parts stay env-overridable (CRAWL_SCHEDULE_DAY/HOUR/MINUTE).
    crawl_schedule_day: str = field(default_factory=lambda: _env("CRAWL_SCHEDULE_DAY", "mon"))
    crawl_schedule_hour: int = field(default_factory=lambda: _env_int("CRAWL_SCHEDULE_HOUR", 6))
    crawl_schedule_minute: int = field(default_factory=lambda: _env_int("CRAWL_SCHEDULE_MINUTE", 0))
    timezone: str = field(default_factory=lambda: _env("TCIP_TIMEZONE", "Asia/Kolkata"))
    # When true (default), the Monday slot runs the full weekly pipeline and regenerates
    # the roadmap. Set WEEKLY_PIPELINE_ENABLED=false to fall back to a crawl-only weekly
    # job (the pre-v22 behaviour) without touching any other config.
    weekly_pipeline_enabled: bool = field(default_factory=lambda: _env_bool("WEEKLY_PIPELINE_ENABLED", True))
    weekly_pipeline_use_llm: bool = field(default_factory=lambda: _env_bool("WEEKLY_PIPELINE_USE_LLM", False))

    # --- embeddings --------------------------------------------------------
    embedding_provider: str = field(default_factory=lambda: _env("EMBEDDING_PROVIDER", "sentence-transformers"))
    embedding_model: str = field(default_factory=lambda: _env("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"))
    embedding_batch_size: int = field(default_factory=lambda: _env_int("EMBEDDING_BATCH_SIZE", 32))
    hashing_dim: int = field(default_factory=lambda: _env_int("HASHING_DIM", 512))
    openai_api_key: str = field(default_factory=lambda: _env("OPENAI_API_KEY"))

    # --- chunking ----------------------------------------------------------
    chunk_target_chars: int = field(default_factory=lambda: _env_int("CHUNK_TARGET_CHARS", 1100))
    chunk_max_chars: int = field(default_factory=lambda: _env_int("CHUNK_MAX_CHARS", 1800))
    chunk_overlap_chars: int = field(default_factory=lambda: _env_int("CHUNK_OVERLAP_CHARS", 150))

    # --- LLM ---------------------------------------------------------------
    groq_api_key: str = field(default_factory=lambda: _env("GROQ_API_KEY"))
    groq_model: str = field(default_factory=lambda: _env("GROQ_MODEL", "llama-3.3-70b-versatile"))
    groq_models: List[str] = field(
        default_factory=lambda: _env_list(
            "GROQ_MODELS",
            "llama-3.3-70b-versatile,llama-3.1-8b-instant,deepseek-r1-distill-llama-70b,gemma2-9b-it,qwen/qwen3-32b",
        )
    )
    llm_temperature: float = field(default_factory=lambda: _env_float("LLM_TEMPERATURE", 0.1))
    llm_max_tokens: int = field(default_factory=lambda: _env_int("LLM_MAX_TOKENS", 1600))
    llm_timeout: int = field(default_factory=lambda: _env_int("LLM_TIMEOUT", 90))

    # --- retrieval ---------------------------------------------------------
    retrieval_top_k: int = field(default_factory=lambda: _env_int("RETRIEVAL_TOP_K", 8))
    retrieval_candidates: int = field(default_factory=lambda: _env_int("RETRIEVAL_CANDIDATES", 40))
    # Re-rank retrieved chunks by source priority (research > blog > LinkedIn > calendar) so
    # official Takshashila research surfaces first. Semantic fusion still orders within a tier.
    retrieval_source_weighting: bool = field(default_factory=lambda: _env_bool("RETRIEVAL_SOURCE_WEIGHTING", True))
    hybrid_alpha: float = field(default_factory=lambda: _env_float("HYBRID_ALPHA", 0.6))  # weight on dense score
    min_evidence_score: float = field(default_factory=lambda: _env_float("MIN_EVIDENCE_SCORE", 0.18))

    # --- news --------------------------------------------------------------
    news_api_key: str = field(default_factory=lambda: _env("NEWS_API_KEY"))
    github_token: str = field(default_factory=lambda: _env("GITHUB_TOKEN"))
    sources_file: str = field(default_factory=lambda: _env("SOURCES_FILE", ""))
    news_rss_feeds: List[str] = field(
        default_factory=lambda: _env_list(
            "NEWS_RSS_FEEDS",
            ",".join(
                [
                    "https://www.thehindu.com/news/national/feeder/default.rss",
                    "https://indianexpress.com/section/india/feed/",
                    "https://www.thehindu.com/opinion/feeder/default.rss",
                    "https://news.google.com/rss/search?q=India+technology+policy&hl=en-IN&gl=IN&ceid=IN:en",
                    "https://news.google.com/rss/search?q=India+geospatial+OR+semiconductor+OR+defence+policy&hl=en-IN&gl=IN&ceid=IN:en",
                    "https://news.google.com/rss/search?q=India+foreign+policy+OR+China+OR+trade&hl=en-IN&gl=IN&ceid=IN:en",
                    "https://news.google.com/rss/search?q=%22Takshashila+Institution%22&hl=en-IN&gl=IN&ceid=IN:en",
                ]
            ),
        )
    )
    news_max_per_feed: int = field(default_factory=lambda: _env_int("NEWS_MAX_PER_FEED", 40))
    news_lookback_days: int = field(default_factory=lambda: _env_int("NEWS_LOOKBACK_DAYS", 14))

    # --- source hierarchy & correlation weighting (transparent / configurable) --------
    # The influence a source has on an article's policy-fit score is set by its trust tier.
    # This table is the single source of truth and is fully overridable via the
    # SOURCE_TIER_WEIGHTS env var (a JSON object). Highly-reliable, Takshashila-relevant
    # mastheads (NYT, WSJ, Washington Post, Reuters, The Hindu, Mint, HT, Xinhua) sit at the
    # top; aggregators lower; low-signal imagery feeds (NASA/ESA) get a small weight rather
    # than being disabled, so they are still ingested but never outrank a flagship outlet.
    source_tier_weights: dict = field(
        default_factory=lambda: _env_json(
            "SOURCE_TIER_WEIGHTS",
            {
                "primary": 1.0,      # official / government / primary record
                "flagship": 0.92,    # NYT, WSJ, WaPo, Reuters, AP, BBC, FT, Hindu sci-tech
                "research": 0.85,    # think tanks, arXiv, Brookings, RAND, CSIS, Carnegie
                "established": 0.80,  # Mint, Hindustan Times, Indian Express, Xinhua
                "aggregator": 0.60,  # Google News topic queries
                "other": 0.55,       # unclassified
                "low": 0.40,         # low-signal / imagery feeds (NASA, ESA) — kept, de-weighted
            },
        )
    )
    # The five-factor policy-fit weights. internal_depth and research_match dominate so a
    # recommendation rests first on Takshashila's own body of research, not a broad theme
    # overlap; source_quality is a meaningful third so reliable outlets rank above aggregators.
    # Overridable via CORRELATION_WEIGHTS (JSON). Keys must sum to ~1.0; they are renormalised
    # if they do not, so a partial override cannot silently distort the score.
    correlation_weights: dict = field(
        default_factory=lambda: _env_json(
            "CORRELATION_WEIGHTS",
            {
                "internal_depth": 0.30,
                "research_match": 0.28,
                "theme_fit": 0.16,
                "source_quality": 0.16,
                "recency": 0.10,
            },
        )
    )

    # --- linkedin csv ingestion -------------------------------------------
    # Glob(s) used to auto-detect scraped LinkedIn post CSVs in the raw directory.
    # Nothing is hardcoded to a filename; the default matches any *.csv export.
    linkedin_csv_globs: List[str] = field(
        default_factory=lambda: _env_list("LINKEDIN_CSV_GLOBS", "*.csv")
    )
    # Minimum word count for a post to be embedded (drops empty / trivial posts).
    linkedin_min_words: int = field(default_factory=lambda: _env_int("LINKEDIN_MIN_WORDS", 5))

    # --- google calendar (service account) --------------------------------
    gcal_enabled: bool = field(default_factory=lambda: _env_bool("GCAL_ENABLED", False))
    gcal_credentials_file: str = field(
        default_factory=lambda: _env("GCAL_CREDENTIALS_FILE", "service_account.json")
    )
    gcal_calendar_id: str = field(default_factory=lambda: _env("GCAL_CALENDAR_ID", ""))
    gcal_scopes: List[str] = field(
        default_factory=lambda: _env_list(
            "GCAL_SCOPES", "https://www.googleapis.com/auth/calendar.readonly"
        )
    )
    gcal_lookback_days: int = field(default_factory=lambda: _env_int("GCAL_LOOKBACK_DAYS", 3650))
    gcal_future_days: int = field(default_factory=lambda: _env_int("GCAL_FUTURE_DAYS", 365))
    gcal_max_events: int = field(default_factory=lambda: _env_int("GCAL_MAX_EVENTS", 5000))
    gcal_page_size: int = field(default_factory=lambda: _env_int("GCAL_PAGE_SIZE", 250))
    gcal_sync_cron_hour: int = field(default_factory=lambda: _env_int("GCAL_SYNC_CRON_HOUR", 6))
    gcal_sync_on_startup: bool = field(default_factory=lambda: _env_bool("GCAL_SYNC_ON_STARTUP", False))

    # --- opeds (Takshashila's own listing of externally-published op-eds) --
    # Takshashila's op-eds appear on partner mastheads (The Hindu, Mint, etc.) and are
    # listed on the institution's own News page. The crawler stays on-host and so records
    # those as references without ingesting them, which is why op-eds were not retrievable.
    # This ingests the institution's *own* listing — title, author, date, outlet, link —
    # so each op-ed is searchable, without scraping any partner's article body.
    opeds_index_urls: List[str] = field(
        default_factory=lambda: _env_list("OPEDS_INDEX_URLS", "https://takshashila.org.in/pages/news/")
    )

    # --- weekly planner: calendar noise control ---------------------------
    # The content pipeline is for *publishable* activity, so internal meetings
    # ("red scrub", stand-ups, 1:1s, syncs) must not surface as content suggestions.
    # A calendar event reaches the planner only if it is a publishable type or has an
    # external audience, and never if its title matches the noise blocklist below.
    planner_exclude_internal: bool = field(default_factory=lambda: _env_bool("PLANNER_EXCLUDE_INTERNAL", True))
    # Do not re-recommend the same news story (or the same lead topic) that was already a
    # Strong/Worth recommendation within this many prior weeks. Pranay flagged the W32→W33
    # roadmaps repeating the same items; this is the cross-week de-duplication window.
    # Set to 0 to disable cross-week suppression entirely.
    planner_repeat_cooldown_weeks: int = field(default_factory=lambda: _env_int("PLANNER_REPEAT_COOLDOWN_WEEKS", 1))
    planner_publishable_event_types: List[str] = field(
        default_factory=lambda: _env_list(
            "PLANNER_PUBLISHABLE_EVENT_TYPES", "Podcast,Course,Workshop,Public Event"
        )
    )
    planner_event_noise: List[str] = field(
        default_factory=lambda: _env_list(
            "PLANNER_EVENT_NOISE",
            ",".join(
                [
                    "red scrub", "redscrub", "tank scrub", "tankscrub", "scrub",
                    "weekly ops", "weekly operations", "weekly review", "aiforward",
                    "standup", "stand-up", "stand up", "sync", "1:1", "one on one",
                    "one-to-one", "catch up", "catch-up", "all hands", "all-hands",
                    "team meeting", "weekly meeting", "daily", "check-in", "checkin",
                    "retro", "retrospective", "sprint", "grooming", "planning meeting",
                    "internal review", "admin", "leave", "holiday", "ooo",
                    "out of office", "lunch", "birthday", "review meeting",
                ]
            ),
        )
    )

    # --- event promotion (marketing push) ---------------------------------
    # The weekly pipeline surfaces upcoming *publishable* events (never internal meetings)
    # for the marketing team to promote, flagged by urgency. Anything within `urgent_days`
    # is shouted about; within `soon_days` is a nudge; out to `horizon_days` is listed.
    promote_horizon_days: int = field(default_factory=lambda: _env_int("PROMOTE_HORIZON_DAYS", 21))
    promote_urgent_days: int = field(default_factory=lambda: _env_int("PROMOTE_URGENT_DAYS", 3))
    promote_soon_days: int = field(default_factory=lambda: _env_int("PROMOTE_SOON_DAYS", 7))
    # How many days before an event marketing should start promoting. A single default plus
    # per-event-type overrides (a cohort induction needs more runway than a podcast drop).
    # Overridable via PROMOTE_LEAD_DAYS_BY_TYPE (JSON).
    promote_lead_days: int = field(default_factory=lambda: _env_int("PROMOTE_LEAD_DAYS", 7))
    promote_lead_days_by_type: dict = field(
        default_factory=lambda: _env_json(
            "PROMOTE_LEAD_DAYS_BY_TYPE",
            {
                "Course": 10, "Workshop": 10, "Conference": 12, "Public Event": 7,
                "Talk": 7, "Webinar": 7, "Lecture": 7, "Podcast": 3,
            },
        )
    )
    # The content planner surfaces upcoming publishable events as promotion opportunities.
    # These bound how many appear so a busy calendar never floods the roadmap.
    planner_include_weekend: bool = field(default_factory=lambda: _env_bool("PLANNER_INCLUDE_WEEKEND", True))
    planner_max_events: int = field(default_factory=lambda: _env_int("PLANNER_MAX_EVENTS", 6))
    planner_max_events_per_day: int = field(default_factory=lambda: _env_int("PLANNER_MAX_EVENTS_PER_DAY", 2))

    # --- app ---------------------------------------------------------------
    app_title: str = field(default_factory=lambda: _env("APP_TITLE", "Takshashila Content Intelligence Platform"))
    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "INFO"))

    def ensure_dirs(self) -> None:
        for path in [
            self.data_dir,
            self.raw_dir,
            self.kb_dir,
            self.vector_dir,
            self.doc_dir,
            self.log_dir,
            self.roadmaps_dir,
        ]:
            path.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_dirs()
