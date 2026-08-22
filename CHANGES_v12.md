# TCIP v12 — Quality Improvements

This release **modifies the existing platform in place**. The architecture, folder layout,
pipeline, modules and features are unchanged; every change is an internal quality
improvement. The four substantive changes are: a rebuilt LinkedIn knowledge base, removal
of internal-meeting noise from the content pipeline, an expanded and better-weighted
external news catalogue, and a fix that finally makes op-eds retrievable.

Baseline test suite: **124 passing**. After these changes: **135 passing** (11 new tests,
no regressions).

---

## 1. Files changed and why

### Modified

**`ingest/linkedin_ingest.py`** — *Highest-priority change.*
The new LinkedIn export (`…All posts.csv` + `…Metrics.csv`) is the official page export in
CSV form. Two problems made the old path unusable for it:
1. Its post text lives in the **"Post title"** column, and the file has a one-line banner
   above the header — the old scraped-CSV path read that banner as the header and resolved
   **every field to nothing**.
2. The old content-export path stored only a headline and metrics, never the post body, so
   mirrored documents had almost no text to search.

Added a dedicated official-export path: `_read_official_csv` (skips the banner),
`is_official_posts_csv` / `is_official_metrics_csv` (header-signature detection),
`build_linkedin_representation` (derives summary, keywords, themes, mission/policy/research
domains, semantic tags, hashtags, mentions, external links and reading time from the post's
own text using the platform's existing extractors), `ingest_official_posts_csv` and
`ingest_official_metrics_csv`. `ingest_linkedin` now routes the two official CSVs to these,
while the `.xlsx` and genuine scraped-CSV paths are untouched. `_mirror_post_document` was
extended, **backward-compatibly**, to use the generated summary/keywords/mission tags when
present (absent keys → identical prior behaviour). Dedup is on the activity URN and a content
hash; unchanged posts are not reprocessed.

**`ingest/opeds_ingest.py`** *(new)* — see §4.

**`planner/weekly_planner.py`** — see §2. Added `_is_publishable_event` and applied it in
`_upcoming_events`.

**`news/sources/registry.py`** — see §3. Added the requested outlets to `DEFAULT_SOURCES`
(with correct tiers and conservative enable flags) and added `validate_sources` /
`apply_validation` for live feed validation.

**`news/sources/base.py`** — added the `flagship` trust tier to `TRUST_TIERS`.

**`news/correlate.py`** — added `flagship` to `TIER_WEIGHT`/`TIER_NOTE` and a
`FLAGSHIP_OUTLETS` URL-inference set; raised the **source-quality weight** in the policy-fit
score from 0.12 to 0.16 (Pranay's request that reliable sources weigh more), rebalanced so
the five weights still sum to 1.0 with internal research still dominant.

**`crawler/extractor.py`** — added `/pages/news`, `/opeds`, `/op-ed`, `/oped` → `OpEd` to
the URL classifier, ordered **before** the generic `/news` rule so the op-ed index is not
mis-typed as generic news.

**`config/settings.py`** — new, fully overridable settings: `opeds_index_urls`,
`planner_exclude_internal`, `planner_publishable_event_types`, `planner_event_noise`.

**`scripts/manage.py`** — new `ingest-opeds` command; `sources` gained `--validate` and
`--apply` flags.

**`tests/test_new_features.py`** — updated one tier assertion: The Hindu is now a Tier A
(`flagship`) masthead, per the new weighting; added coverage that an ordinary national
outlet stays `established`.

### Added

- **`ingest/opeds_ingest.py`** — op-ed ingestion module (§4).
- **`tests/test_v12_improvements.py`** — 11 tests covering all four changes.
- **`data/raw/Linkedin_Takshashila-All_posts.csv`**, **`…-Metrics.csv`** — the new LinkedIn
  export, shipped so the platform runs out of the box (§5).

---

## 2. Calendar noise removed from the content pipeline

Pranay flagged internal meetings ("red scrub") appearing as content suggestions. The content
pipeline is for *publishable* activity, so `_upcoming_events` now filters events through
`_is_publishable_event`: an event reaches the planner only if it is a publishable type
(`Podcast`, `Course`, `Workshop`, `Public Event`) or has an external audience, and never if
its title matches the noise blocklist (`red scrub`, `standup`, `sync`, `1:1`, `catch up`,
`all hands`, `review meeting`, …). All lists are env-overridable; set
`PLANNER_EXCLUDE_INTERNAL=false` to disable. Nothing changes for external events.

## 3. External news sources expanded and weighted

Added, using **official public RSS only** (no scraping of paywalled article bodies):
NYT (World/Technology/Asia-Pacific), Washington Post (World), BBC (World/Asia), The Hindu
(Sci-Tech), Mint, Hindustan Times, Indian Express (Technology), Brookings, CSIS — enabled.
WSJ (headline feed), Financial Times, Reuters, AP, Xinhua, RAND, Carnegie — shipped
**disabled** with a note because they are paywalled or have discontinued public RSS.

Validate before relying on any feed:

```bash
python scripts/manage.py sources --validate          # report reachable feeds
python scripts/manage.py sources --validate --apply   # enable working, disable failing
```

A broken or paywalled feed never breaks the pipeline — connectors already fail gracefully,
and the validator persists a reviewed `data/sources.json`.

**Weighting:** a new `flagship` tier (weight 0.92) sits above `established` (0.80) so Tier A
mastheads (NYT, Reuters, AP, BBC, The Hindu, FT, Brookings, RAND, CSIS) influence ranking
more strongly, and the source-quality component of the policy-fit score now carries more
weight — both as Pranay requested. Internal research depth and the best research match still
dominate the score.

## 4. Op-ed retrieval fixed

**Root cause:** Takshashila's op-eds are published on partner mastheads and merely *listed*
on `takshashila.org.in/pages/news/`, linking out. The on-host crawler records off-site links
as references without ingesting them, so op-ed content never entered the knowledge base.

**Fix:** `ingest/opeds_ingest.py` reads the institution's **own** listing and materialises
one knowledge-base document per op-ed from the title, author(s), date, outlet and external
URL — **no partner article body is fetched**, so this is well within terms of service. Each
document is stored with `source_type='website'` (so it flows through chunking, embedding,
retrieval, the dashboard and the planner unchanged) and `department='OpEd'` +
`metadata.content_type='OpEd'` for filtering. Dedup is by URL; unchanged listings are not
reprocessed. Run with:

```bash
python scripts/manage.py ingest-opeds
python scripts/manage.py build-kb        # chunk + embed the new op-ed documents
```

After ingestion, op-eds are retrievable by topic, person, outlet, theme and date.

---

## 5. Migration: replacing the old LinkedIn CSV

1. Delete the old `posts.csv` from `data/raw/` if present.
2. Place the two new files in `data/raw/` (already shipped in this package):
   `Linkedin_Takshashila-All_posts.csv` and `Linkedin_Takshashila-Metrics.csv`.
   Detection is by header signature, so the exact filenames do not matter.
3. Rebuild:
   ```bash
   python scripts/manage.py ingest-linkedin
   python scripts/manage.py ingest-opeds
   python scripts/manage.py build-kb
   ```

Notes:
- `…All posts.csv` supplies per-post text **and** per-post metrics. `…Metrics.csv` is a
  **daily aggregate** time-series (not per-post), so it is stored in `linkedin_daily` for the
  dashboard's trend analytics and is deliberately **not** force-joined onto individual posts.
- Re-running is safe and incremental: unchanged posts are skipped, and the aggregate
  `Total`/`Sponsored` summary rows in the export are ignored.
- No schema migration is required — the `linkedin_posts`, `linkedin_daily` and `documents`
  tables already carry every column used.

## 6. New dependencies

**None.** All new code uses libraries already in `requirements.txt`
(`beautifulsoup4`, `requests`, `pandas`, `feedparser`).

## 7. Verification checklist

- [x] Full suite green: **135 passed** (was 124; +11 new, 0 regressions).
- [x] LinkedIn official export ingested end-to-end from the real files: **782 posts, every
      one with full body text; 782 mirrored documents; 365 daily-metric rows.**
- [x] LinkedIn posts semantically retrievable by topic/person/policy (verified with the
      offline hashing embedder; production sentence-transformers improves recall further).
- [x] Aggregate `Total`/`Sponsored` rows skipped; re-ingest is incremental.
- [x] Planner drops internal meetings ("red scrub", stand-ups, 1:1s) and keeps podcasts,
      courses and public events.
- [x] Source catalogue loads with 36 sources; `flagship` tier outranks `established`;
      `sources --validate` reports feed reachability without breaking on failures.
- [x] Op-eds parsed (title/author/date/outlet), materialised as documents, retrievable by
      topic and author, and incremental on re-ingest.
- [x] No broken imports, paths, CLI commands, or app smoke test; dashboard, planner,
      correlation, weekly PDF, embeddings, FAISS, retrieval and crawler unchanged.
