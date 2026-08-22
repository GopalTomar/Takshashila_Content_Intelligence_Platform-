# Takshashila Content Intelligence Platform (TCIP)

A single, self-hosted platform that turns everything the Takshashila Institution publishes —
its website, its PDFs, its LinkedIn posts and its calendar — plus a live feed of external news
and research, into one searchable, citable knowledge base, and then uses that base to help the
institution decide **what to write next**.

Everything runs locally. Every answer the platform gives is traceable to a stored source; where
the evidence is absent, it says so rather than inventing one.

---

## 1. The problem

A policy think tank produces a large, scattered body of work — research papers, discussion
documents, blog posts, podcast pages, LinkedIn updates, events — and operates inside a fast-moving
external conversation of news, other think tanks and research. Two practical problems follow:

1. **The institution's own knowledge is hard to search as one thing.** A publication, a LinkedIn
   post and a calendar event about the same topic live in different places and formats. There is
   no single place to ask "what have we said about semiconductors?" and get a grounded answer with
   citations.

2. **It is hard to decide what to publish next.** Which news is worth building policy work around?
   Which topics is the wider world discussing that the institution has *not* covered? What should
   the content calendar for next week actually contain, and why?

TCIP addresses both: it builds one grounded knowledge base across all internal sources, and it
layers decision-support engines (correlation, policy triage, coverage-gap analysis, a content
planner) on top of it.

---

## 2. The approach

The design principle is **one pipeline, many sources, grounded output**.

- Every source — website, PDF, LinkedIn CSV, Google Calendar, external news — is normalised into
  the *same* internal document shape and passes through the *same* steps: validate → clean →
  chunk → embed → index → retrieve. There is no separate vector store per source.
- Retrieval is **hybrid**: lexical (BM25) search fused with dense (vector) search, so it finds
  both paraphrased matches and rare proper nouns (e.g. "IN-SPACe", "NavIC").
- Answers are **grounded**: the language model only sees retrieved passages and must cite them;
  if nothing clears the evidence threshold, the platform returns "No supporting evidence found".
- The platform is **offline-capable**: it runs without any API key using a lexical embedding
  fallback and an extractive answer mode, and upgrades to a local neural embedder and a hosted LLM
  when those are configured.

---

## 3. Inputs (what the platform actually consumes)

| Input | Form | How it enters |
|---|---|---|
| Takshashila website | HTML pages + linked PDFs on `takshashila.org.in` | Built-in crawler |
| LinkedIn posts | Scraped post CSV (rich metadata) and/or the official page-export `.xlsx` | File in `data/raw/` |
| Google Calendar | Live Calendar API (service account) or an exported `events.json` | API sync or file |
| External news & research | RSS/Atom feeds, arXiv, GitHub releases, REST/JSON APIs, NewsAPI, HTML pages | Connector framework |
| Mission definition | Theme → priority weights for the institution's agenda | `config/mission.py` (overridable via `data/mission.json`) |

All paths, globs, calendar IDs, credential locations, feed lists, scopes and schedules come from
configuration or environment variables — nothing is hardcoded.

---

## 4. What was built (the components, all present in the codebase)

### Ingestion — turning every source into normalised documents
- **Website crawler** (`crawler/`): resumable, incremental crawl of the institution's site. It
  respects `robots.txt`, follows sitemaps, extracts full text and metadata, downloads and reads
  cited PDFs on-host, classifies each page by content type (Publication, Blog, Newsletter, Book,
  Podcast, Event, Person, etc.), detects change via content hashes, and stays on-host (external
  PDFs are recorded as references, not downloaded).
- **LinkedIn CSV ingestion** (`ingest/linkedin_ingest.py`, `ingest/csv_schema.py`): auto-detects a
  scraped post CSV in `data/raw/`, resolves its columns by *logical field with synonyms* (no
  hardcoded column names, missing columns handled gracefully), cleans the post text into the
  document body, and preserves rich metadata (engagement, hashtags, mentions, tagged people and
  organisations, language, reading time, content hash, timestamps) as searchable fields.
  Duplicates are skipped by content hash and unchanged posts are not reprocessed (incremental).
- **Google Calendar ingestion** (`ingest/gcal_source.py`, `ingest/calendar_ingest.py`):
  authenticates with a **service account** (no OAuth, no browser, no token cache), pulls events
  from the Calendar API, and feeds them through the *same* normaliser and document-mirroring path
  as every other source. Sync is **incremental** via a stored sync token (with an automatic
  full-sync fallback when the token expires), and cancelled events are removed. It also ingests a
  raw Calendar-API `events.json` from a file when the live API is not used.
- **News connector framework** (`news/sources/`): a source-agnostic plugin layer. Six connector
  types ship — `rss`, `arxiv`, `github_releases`, `rest`, `newsapi`, `html` — each behind a common
  interface with retry, timeout, a browser-agent fallback, logging and graceful failure, so a
  failing source never stops the others. Adding a source is a JSON entry in the catalogue, not a
  code change.

### Knowledge base — one searchable index
- **Chunker** (`knowledge_base/chunker.py`): structure-aware. It splits on headings, then
  paragraphs, then sentences, merges adjacent short paragraphs, carries the nearest heading down,
  and only falls back to a hard character cut when a single sentence exceeds the maximum. Chunks
  keep their document metadata attached.
- **Embeddings** (`embeddings/embedder.py`): a local `sentence-transformers` model by default
  (e.g. `all-MiniLM-L6-v2`), with a dependency-free hashed-n-gram lexical fallback so the platform
  always runs, even offline.
- **Vector store** (`vector_db/faiss_store.py`): a FAISS index (with a NumPy fallback). One index
  holds chunks from *all* sources; each vector carries its chunk id so retrieval can map back to
  the exact document, chunk, URL and metadata.

### Retrieval & answering
- **Hybrid retriever** (`rag/retriever.py`): BM25 lexical search fused with dense vector search
  under a configurable weight, with metadata filtering (source type, author, programme, content
  type, theme) applied before scoring. The raw cosine and BM25 values — not the fused rank — decide
  whether a chunk counts as real evidence.
- **RAG pipeline** (`rag/pipeline.py`): retrieves, builds a context of the strongest chunks, and
  asks the LLM (Groq, default `llama-3.3-70b-versatile`) to answer *only* from that context, citing
  each claim as `[S1] [S2] …`. Answers are formatted as a bold lead sentence followed by bulleted,
  individually-cited points, with Short / Standard / Detailed length options. Without an API key it
  returns an extractive answer from the retrieved passages instead. Absent evidence yields an
  explicit "No supporting evidence found".

### Decision-support engines
- **Correlation engine** (`news/correlate.py`): for a given news article, it finds the internal
  research documents, calendar events and past LinkedIn posts that discuss the same topic —
  semantically, not by shared label — each with a score and the method that produced it. It then
  produces evidence-bound suggested actions (every suggestion cites a real source).
- **Policy triage** (`news/correlate.py`): each ingested article is scored for how sound a basis it
  is for the institution's own work, from five transparent, stored-data components — internal
  research depth, best research match, theme fit with the corpus, source quality (primary >
  established > research > aggregator), and recency — and banded **Strong candidate / Worth
  considering / Monitor / Not a fit**. Each rating can be opened to show *why*, compared against the
  specific, semantically-matched internal documents.
- **Coverage-gap analysis** (`news/gap_analysis.py`, `config/mission.py`): across everything
  ingested, it compares external attention against internal coverage, weighted by how central each
  theme is to the institution's mission, and bands themes **Priority gap / Under-covered / Stale /
  Covered** with a plain-language "the problem is…" statement grounded in the mission and the counts
  (not asserted by a model).
- **Content planner** (`planner/weekly_planner.py`, `planner/roadmap_pdf.py`): assembles a
  seven-day content calendar from the calendar, policy-triaged news and engagement analytics —
  creating an item only where evidence supports it, leaving a day blank otherwise. Each item names
  the specific matched publication and carries its evidence with links. The week exports as a
  branded PDF roadmap (Takshashila house style, lighthouse logo) with a marketing-team "week at a
  glance" schedule and a full evidence-backed detail view.
- **Priority engine & daily checklist** (`planner/priority_engine.py`, `planner/checklist.py`):
  ranks what to respond to today from the news correlation, calendar and plan, and generates a daily
  checklist where each item carries a reason ("why this is here") and its evidence.
- **Marketing analytics** (`analytics/linkedin_analytics.py`): trend, timing, format/author, theme
  and top-post analysis of the LinkedIn page metrics, using medians so a single viral post does not
  dominate.

### Interfaces
- **Streamlit dashboard** (`app.py`, `dashboard/`): twelve sections — Home, Calendar, Knowledge
  Base, RAG Search, Current News, Correlation Engine, Coverage Gaps, Content Planner, Marketing
  Analytics, Daily Checklist, Universal Search, Admin.
- **Command-line interface** (`scripts/manage.py`): every operation is scriptable (see §7).
- **Scheduler** (`crawler/scheduler.py`): APScheduler jobs for the weekly crawl, daily news refresh
  and daily analytics, plus an optional calendar sync job registered only when the feature is
  enabled — so existing job sets are unchanged.
- **SQLite database** (`database/`): the single store for pages, documents, chunks, events, LinkedIn
  posts, news, correlations, priorities, checklist items and job history, with additive migrations.

---

## 5. How it works, end to end

```
                          +----------------------- SOURCES -------------------------+
  Takshashila website --> | crawler ----------+                                     |
  Cited PDFs (on-host) -> | crawler ----------+                                     |
  LinkedIn post CSV ----> | linkedin_ingest --+                                     |
  Google Calendar ------> | gcal_source /     |   normalise into ONE document shape |
                          | calendar_ingest --+   (title, body, author, date, url,  |
  News / arXiv / GitHub / | news connectors --+    source_type, themes, metadata)   |
  REST / NewsAPI / HTML ->|                                                         |
                          +---------------------------+-----------------------------+
                                                      |
                                                      v
                     +---------------------- KNOWLEDGE BASE ------------------------+
                     |  chunker (structure-aware) -> embedder -> FAISS index        |
                     |  documents + chunks + vectors, one SQLite + one index        |
                     +----------------------------+--------------------------------+
                                                  |
                                                  v
                     +---------------------- RETRIEVAL -----------------------------+
                     |  hybrid: BM25 (lexical) + dense (vector) + metadata filter    |
                     +----------------------------+--------------------------------+
                                                  |
                                                  v
        +-------------------------------- CONSUMERS ----------------------------------------+
        |  RAG Search (grounded, cited answers)      Correlation engine (news <-> internal) |
        |  Universal Search (across every store)     Policy triage (what to build on)       |
        |  Coverage Gaps (what's missing vs mission) Content Planner (+ PDF roadmap)        |
        |  Priority engine + Daily checklist         Marketing analytics                    |
        +-----------------------------------------------------------------------------------+
```

**The one-line summary of each stage:**

1. **Discover** — each source's ingester or connector pulls raw items.
2. **Normalise** — every item becomes the same document (title, body, author, date, URL,
   `source_type`, themes, and source-specific metadata).
3. **Validate & clean** — mojibake repaired, HTML fragments stripped, whitespace normalised, empty
   and trivially short items dropped, author fields validated.
4. **Deduplicate** — by content hash, so the same content is not embedded or indexed twice.
5. **Chunk** — structure-aware splitting that preserves paragraphs and metadata.
6. **Embed** — local neural model (or lexical fallback) turns each chunk into a vector.
7. **Index** — one FAISS index over all chunks; each vector maps back to its exact chunk.
8. **Retrieve** — hybrid lexical + dense search, with optional metadata filters.
9. **Answer / analyse** — grounded RAG answers, correlation, policy triage, gap analysis, planning.

Incremental everywhere: re-running an ingest only processes new or changed items; the crawler
re-crawls by content-hash comparison; the calendar sync uses a sync token.

---

## 6. Setup and first build

```bash
# 1. Create a virtual environment and install dependencies
python -m venv .venv
.venv\Scripts\activate            # Windows
pip install -r requirements.txt   # or requirements-minimal.txt for the lean set

# 2. Configure (optional but recommended)
copy .env.example .env            # then edit: GROQ_API_KEY, calendar settings, etc.

# 3. Initialise the database
python scripts/manage.py init

# 4. Bring in the sources
python scripts/manage.py crawl              # crawl the website (+ on-host PDFs)
python scripts/manage.py ingest-linkedin    # ingest the LinkedIn CSV / xlsx in data/raw
python scripts/manage.py ingest-calendar    # ingest events.json in data/raw ...
python scripts/manage.py sync-calendar      # ... OR pull live via the service account
python scripts/manage.py news               # refresh external sources + correlate

# 5. Build the searchable knowledge base (chunk -> embed -> index)
python scripts/manage.py build-kb

# 6. Run it
streamlit run app.py                        # dashboard at http://localhost:8501
```

### Where files go
- LinkedIn CSV → `data/raw/` (any `*.csv`; the glob is `LINKEDIN_CSV_GLOBS`).
- Calendar export → `data/raw/events.json` (raw Calendar-API JSON is auto-detected).
- Service-account key → `data/service_account.json` (path set by `GCAL_CREDENTIALS_FILE`).

> Security: never commit a real `service_account.json`. Treat any key that has been shared as
> compromised and rotate it in Google Cloud Console.

---

## 7. Command reference (`python scripts/manage.py ...`)

| Command | Does |
|---|---|
| `init` | Create the database schema |
| `crawl` | Crawl the website incrementally (`--full` for a full crawl) |
| `ingest-linkedin` | Ingest LinkedIn CSV/xlsx from `data/raw` |
| `ingest-calendar` | Ingest a calendar export file from `data/raw` |
| `sync-calendar` | Pull the calendar live via the service account (`--full` to ignore the sync token) |
| `calendar-status` | Show calendar configuration, last sync, events indexed |
| `news` | Refresh all news sources and correlate against the knowledge base |
| `sources` | List configured ingestion sources (`--write-catalogue` to create `data/sources.json`) |
| `gaps` | Run mission-weighted coverage-gap analysis |
| `build-kb` | Re-chunk, re-embed and re-export the knowledge base |
| `ask "..."` | Ask a grounded question from the command line |
| `plan` / `priorities` | Generate the weekly plan / today's priorities |
| `status` / `doctor` | Report counts, health, network and configuration |
| `repair` | Fix mojibake, HTML fragments and author pollution in stored data |
| `dedupe` | Collapse duplicate LinkedIn rows |
| `resume` / `retry-failed` / `verify` / `prune-external` | Crawler maintenance |
| `schedule` | Start the background scheduler |
| `reset` | Reset state (use with care) |

---

## 8. Configuration (environment variables)

All optional; sensible defaults apply. Key groups:

- **LLM / embeddings**: `GROQ_API_KEY`, `GROQ_MODEL` (default `llama-3.3-70b-versatile`),
  embedding provider and model.
- **Retrieval**: `RETRIEVAL_TOP_K`, `RETRIEVAL_CANDIDATES`, `HYBRID_ALPHA`, `MIN_EVIDENCE_SCORE`.
- **LinkedIn CSV**: `LINKEDIN_CSV_GLOBS`, `LINKEDIN_MIN_WORDS`, `LINKEDIN_COLUMN_MAP`.
- **Google Calendar**: `GCAL_ENABLED`, `GCAL_CREDENTIALS_FILE`, `GCAL_CALENDAR_ID`, `GCAL_SCOPES`,
  `GCAL_LOOKBACK_DAYS`, `GCAL_FUTURE_DAYS`, `GCAL_MAX_EVENTS`, `GCAL_PAGE_SIZE`,
  `GCAL_SYNC_CRON_HOUR`, `GCAL_SYNC_ON_STARTUP`.
- **News**: `NEWS_API_KEY`, `GITHUB_TOKEN`, `SOURCES_FILE`, `NEWS_RSS_FEEDS`, `NEWS_MAX_PER_FEED`.
- **Crawler / app**: site root, crawl budget and schedule, timezone, log level, database path.

See `.env.example` for the full annotated list.

---

## 9. Expected output

- **A grounded, citable knowledge base** spanning the website, PDFs, LinkedIn posts and calendar,
  queryable in the RAG Search and Universal Search sections and from the `ask` command. Every answer
  links back to its exact sources; absent evidence is stated, not fabricated.
- **A ranked view of what to act on**: policy triage sorts ingested news into build-on-this bands
  with the reasoning shown against existing internal work.
- **A clear picture of what is missing**: coverage-gap analysis names the themes the wider world is
  discussing that the institution has under-covered, weighted by mission.
- **An evidence-backed weekly content plan**, downloadable as a branded PDF roadmap, with a
  marketing schedule and per-item evidence.
- **Operational visibility**: the Admin section and `status`/`doctor` report counts, crawl health,
  calendar sync status, embedding status and job history.

---

## 10. Tech stack

Python · Streamlit (dashboard) · FastAPI (service endpoints) · SQLite (store) · FAISS (vectors) ·
sentence-transformers (embeddings, with a lexical fallback) · BM25 + dense hybrid retrieval · Groq
LLM (`llama-3.3-70b-versatile`, with an extractive fallback) · APScheduler (automation) ·
BeautifulSoup / requests (crawling) · reportlab (PDF) · google-api-python-client + google-auth
(calendar, optional).

---

## 11. Design guarantees

- **One pipeline, one index** — no source bypasses validation, chunking, embedding or indexing, and
  there is no separate vector store per source.
- **Grounded** — the model answers only from retrieved context and cites it; no citation means no
  claim.
- **Configuration-driven** — paths, IDs, globs, feeds, scopes and schedules come from configuration,
  not code.
- **Incremental** — every ingester reprocesses only new or changed items.
- **Offline-capable** — runs with no external key via lexical embeddings and extractive answers,
  and upgrades cleanly when a neural embedder and an LLM key are configured.
- **Backward-compatible extensions** — new sources and features were added without moving folders,
  renaming modules or breaking existing commands, endpoints or dashboard sections.

---

## 12. Repository layout

```
tcip/
|-- app.py                 # Streamlit entry point (12 sections)
|-- config/                # settings + mission definition (all env-driven)
|-- crawler/               # website crawler, fetcher, extractor, robots, scheduler
|-- ingest/                # linkedin_ingest, csv_schema, calendar_ingest, gcal_source
|-- knowledge_base/        # structure-aware chunker + builder
|-- embeddings/            # neural + hashing embedder
|-- vector_db/             # FAISS store (NumPy fallback)
|-- rag/                   # hybrid retriever + grounded pipeline
|-- news/                  # connectors, correlation engine, gap analysis
|-- planner/               # weekly planner, priority engine, checklist, PDF roadmap
|-- analytics/             # LinkedIn analytics
|-- dashboard/             # sections, components, theme
|-- database/              # schema + SQLite helpers (additive migrations)
|-- scripts/manage.py      # command-line interface
|-- tests/                 # 113 tests (unit, integration, dashboard smoke)
+-- data/                  # raw inputs, knowledge base, vectors, SQLite db
```
