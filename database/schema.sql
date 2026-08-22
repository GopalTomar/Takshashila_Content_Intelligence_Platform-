-- Takshashila Content Intelligence Platform — SQLite schema (migration 001)
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

-- ---------------------------------------------------------------- crawler --
CREATE TABLE IF NOT EXISTS pages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    url             TEXT NOT NULL UNIQUE,
    canonical_url   TEXT,
    http_status     INTEGER,
    doc_type        TEXT DEFAULT 'html',      -- html | pdf
    title           TEXT,
    meta_description TEXT,
    author          TEXT,
    published_at    TEXT,
    modified_at     TEXT,
    category        TEXT,
    tags            TEXT,                      -- JSON array
    breadcrumb      TEXT,                      -- JSON array
    headings        TEXT,                      -- JSON array of {level, text}
    body            TEXT,
    images          TEXT,                      -- JSON array of {src, caption}
    pdf_links       TEXT,                      -- JSON array
    videos          TEXT,                      -- JSON array
    outbound_links  TEXT,                      -- JSON array
    inbound_links   TEXT,                      -- JSON array
    entities        TEXT,                      -- JSON object
    keywords        TEXT,                      -- JSON array
    themes          TEXT,                      -- JSON array
    programme       TEXT,
    language        TEXT DEFAULT 'en',
    word_count      INTEGER DEFAULT 0,
    reading_minutes INTEGER DEFAULT 0,
    content_hash    TEXT,
    first_crawled   TEXT,
    last_crawled    TEXT,
    last_changed    TEXT,
    crawl_run_id    TEXT
);
CREATE INDEX IF NOT EXISTS idx_pages_canonical ON pages(canonical_url);
CREATE INDEX IF NOT EXISTS idx_pages_published ON pages(published_at);
CREATE INDEX IF NOT EXISTS idx_pages_author ON pages(author);
CREATE INDEX IF NOT EXISTS idx_pages_hash ON pages(content_hash);

CREATE TABLE IF NOT EXISTS crawl_runs (
    run_id        TEXT PRIMARY KEY,
    started_at    TEXT,
    finished_at   TEXT,
    mode          TEXT,                        -- full | incremental
    pages_seen    INTEGER DEFAULT 0,
    pages_new     INTEGER DEFAULT 0,
    pages_changed INTEGER DEFAULT 0,
    pages_failed  INTEGER DEFAULT 0,
    notes         TEXT
);

CREATE TABLE IF NOT EXISTS crawl_errors (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT,
    url        TEXT,
    error      TEXT,
    occurred_at TEXT
);

-- --------------------------------------------------------- knowledge base --
CREATE TABLE IF NOT EXISTS documents (
    uuid         TEXT PRIMARY KEY,
    source_type  TEXT NOT NULL,               -- website | pdf | calendar | linkedin | news
    source_id    TEXT,
    url          TEXT,
    title        TEXT,
    summary      TEXT,
    body         TEXT,
    author       TEXT,
    programme    TEXT,
    department   TEXT,
    themes       TEXT,                         -- JSON array
    keywords     TEXT,                         -- JSON array
    entities     TEXT,                         -- JSON object
    created_at   TEXT,
    modified_at  TEXT,
    ingested_at  TEXT,
    content_hash TEXT,
    metadata     TEXT                          -- JSON object
);
CREATE INDEX IF NOT EXISTS idx_documents_source ON documents(source_type);
CREATE INDEX IF NOT EXISTS idx_documents_created ON documents(created_at);
CREATE INDEX IF NOT EXISTS idx_documents_author ON documents(author);

CREATE TABLE IF NOT EXISTS chunks (
    chunk_id    TEXT PRIMARY KEY,
    doc_uuid    TEXT NOT NULL REFERENCES documents(uuid) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    text        TEXT NOT NULL,
    char_count  INTEGER,
    heading     TEXT,
    metadata    TEXT,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_uuid);

CREATE TABLE IF NOT EXISTS embeddings (
    chunk_id    TEXT PRIMARY KEY REFERENCES chunks(chunk_id) ON DELETE CASCADE,
    vector_row  INTEGER NOT NULL,
    model       TEXT NOT NULL,
    dim         INTEGER NOT NULL,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_embeddings_model ON embeddings(model);

-- -------------------------------------------------------------- calendar --
CREATE TABLE IF NOT EXISTS events (
    id            TEXT PRIMARY KEY,
    uid           TEXT,
    title         TEXT,
    description   TEXT,
    location      TEXT,
    start_at      TEXT,
    end_at        TEXT,
    all_day       INTEGER DEFAULT 0,
    status        TEXT,
    organizer     TEXT,
    attendees     TEXT,                        -- JSON array
    attendee_count INTEGER DEFAULT 0,
    categories    TEXT,                        -- JSON array
    recurring     INTEGER DEFAULT 0,
    week          TEXT,
    duration_min  INTEGER,
    event_type    TEXT,                        -- podcast | course | workshop | public event | internal | research meeting
    audience      TEXT,                        -- internal | external
    programme     TEXT,
    speakers      TEXT,                        -- JSON array
    meeting_link  TEXT,
    themes        TEXT,                        -- JSON array
    source_file   TEXT,
    ingested_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_start ON events(start_at);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);

-- -------------------------------------------------------------- linkedin --
CREATE TABLE IF NOT EXISTS linkedin_posts (
    post_key       TEXT PRIMARY KEY,
    post_id        TEXT,
    url            TEXT,
    title          TEXT,
    posted_at      TEXT,
    posted_date    TEXT,
    post_type      TEXT,
    content_type   TEXT,
    author         TEXT,
    audience       TEXT,
    word_count     INTEGER,
    impressions    REAL,
    views          REAL,
    clicks         REAL,
    ctr            REAL,
    likes          REAL,
    comments       REAL,
    reposts        REAL,
    follows        REAL,
    engagement_rate REAL,
    n_images       INTEGER,
    n_documents    INTEGER,
    n_videos       INTEGER,
    hashtags       TEXT,
    themes         TEXT,
    source_file    TEXT,
    ingested_at    TEXT,
    body_text      TEXT,
    language       TEXT,
    mentions       TEXT,
    tagged_people  TEXT,
    tagged_organizations TEXT,
    external_links TEXT,
    reading_time_seconds INTEGER,
    content_hash   TEXT
);
CREATE INDEX IF NOT EXISTS idx_li_posted ON linkedin_posts(posted_at);
CREATE INDEX IF NOT EXISTS idx_li_author ON linkedin_posts(author);

CREATE TABLE IF NOT EXISTS linkedin_daily (
    metric_date          TEXT PRIMARY KEY,
    impressions_organic  REAL,
    impressions_sponsored REAL,
    impressions_total    REAL,
    unique_impressions   REAL,
    clicks_total         REAL,
    reactions_total      REAL,
    comments_total       REAL,
    reposts_total        REAL,
    engagement_rate      REAL,
    source_file          TEXT,
    ingested_at          TEXT
);

-- ------------------------------------------------------------------ news --
CREATE TABLE IF NOT EXISTS news_articles (
    id           TEXT PRIMARY KEY,
    url          TEXT UNIQUE,
    headline     TEXT,
    summary      TEXT,
    body         TEXT,
    source       TEXT,
    country      TEXT,
    published_at TEXT,
    fetched_at   TEXT,
    themes       TEXT,
    entities     TEXT,
    keywords     TEXT,
    content_hash TEXT,
    policy_score REAL,
    policy_band  TEXT,
    source_type  TEXT,          -- news | think_tank | research | government | code_release | dataset | rss
    trust_tier   TEXT,          -- primary | established | research | aggregator | other
    author       TEXT,
    tags         TEXT,
    language     TEXT DEFAULT 'en'
);
CREATE INDEX IF NOT EXISTS idx_news_published ON news_articles(published_at);
CREATE INDEX IF NOT EXISTS idx_news_source_type ON news_articles(source_type);

CREATE TABLE IF NOT EXISTS correlations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    news_id      TEXT NOT NULL,
    target_type  TEXT NOT NULL,               -- document | event | linkedin
    target_id    TEXT NOT NULL,
    score        REAL,
    method       TEXT,
    evidence     TEXT,
    computed_at  TEXT,
    UNIQUE(news_id, target_type, target_id)
);
CREATE INDEX IF NOT EXISTS idx_corr_news ON correlations(news_id);

-- --------------------------------------------------------------- planner --
CREATE TABLE IF NOT EXISTS planner_runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    week         TEXT,
    generated_at TEXT,
    engine       TEXT,                         -- rules | rules+llm
    payload      TEXT
);
CREATE INDEX IF NOT EXISTS idx_planner_week ON planner_runs(week);

CREATE TABLE IF NOT EXISTS checklist_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    item_date    TEXT NOT NULL,
    text         TEXT NOT NULL,
    category     TEXT,
    priority     TEXT,
    status       TEXT DEFAULT 'Pending',       -- Pending | Done | Deferred
    notes        TEXT,
    evidence     TEXT,
    reason       TEXT,
    source_key   TEXT,
    created_at   TEXT,
    updated_at   TEXT,
    UNIQUE(item_date, source_key)
);
CREATE INDEX IF NOT EXISTS idx_checklist_date ON checklist_items(item_date);

CREATE TABLE IF NOT EXISTS priorities (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date     TEXT,
    rank         INTEGER,
    band         TEXT,                         -- Critical | High | Medium | Low
    title        TEXT,
    rationale    TEXT,
    evidence     TEXT,
    score        REAL,
    created_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_priorities_date ON priorities(run_date);

-- ---------------------------------------------------------------- system --
CREATE TABLE IF NOT EXISTS app_state (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS job_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name    TEXT,
    started_at  TEXT,
    finished_at TEXT,
    status      TEXT,
    detail      TEXT
);

-- ------------------------------------------------------------- crawling --
-- The frontier is persisted so an interrupted crawl resumes instead of starting
-- again, and so URLs that failed transiently can be retried on a later pass.
CREATE TABLE IF NOT EXISTS crawl_frontier (
    url          TEXT PRIMARY KEY,
    depth        INTEGER DEFAULT 0,
    discovered_at TEXT,
    source       TEXT,                         -- sitemap | link | seed | pdf
    referrer     TEXT,
    state        TEXT DEFAULT 'queued',        -- queued | done | failed | skipped | gone
    attempts     INTEGER DEFAULT 0,
    last_error   TEXT,
    last_attempt_at TEXT,
    run_id       TEXT
);
CREATE INDEX IF NOT EXISTS idx_frontier_state ON crawl_frontier(state);
CREATE INDEX IF NOT EXISTS idx_frontier_run ON crawl_frontier(run_id);
