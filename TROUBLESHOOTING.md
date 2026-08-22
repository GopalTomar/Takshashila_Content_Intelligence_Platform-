# Troubleshooting

Start here before anything else:

```bash
python scripts/manage.py doctor
```

It checks DNS, TCP and HTTP against the site root, reports the state of the knowledge
base and the language model, and tells you which of the three failed.

---

## Crawling

### `ConnectionResetError(10054, 'An existing connection was forcibly closed by the remote host')`

The server, or a firewall or CDN in front of it, dropped a connection the crawler had
been holding open. It is not a fault in your machine and it is expected on a crawl of a
few hundred pages.

The crawler now rebuilds its connection pool whenever this happens, because retrying over
a dead socket cannot succeed, and recycles the pool every `CRAWL_RECYCLE_AFTER` requests
so sockets never get old enough to be dropped. If it still appears often, raise
`CRAWL_DELAY_SECONDS` to 2 or 3: a slower crawl looks less like an attack.

### `NameResolutionError` / `[Errno 11001] getaddrinfo failed`

Your machine's DNS resolver stopped answering for a few seconds. On Windows this happens
under sustained crawling and usually clears by itself.

The crawler waits for the resolver rather than spending its retries against it, with
escalating sleeps up to two minutes. If it persists:

1. `ipconfig /flushdns` (Windows) or `sudo resolvectl flush-caches` (Linux).
2. Set the resolver to `1.1.1.1` or `8.8.8.8` instead of your ISP's.
3. Disconnect a VPN or corporate proxy, or add the site to its bypass list.
4. Re-run `python scripts/manage.py doctor` to confirm the path is healthy.

Anything the crawl missed is still queued:

```bash
python scripts/manage.py retry-failed
python scripts/manage.py verify
```

### The crawl stopped part-way

Nothing is lost. The frontier lives in the `crawl_frontier` table, so:

```bash
python scripts/manage.py resume
```

If the host was unreachable for longer than `CRAWL_ABORT_AFTER_MINUTES`, the crawler stops
deliberately and says so, rather than marking every remaining URL as permanently failed.

### Pages are missing from the knowledge base

```bash
python scripts/manage.py verify
```

The report separates four different situations, which matter for different reasons:

| Line | Meaning |
|---|---|
| `gone_urls` | The site returned 404 or 410. Not a gap — the page no longer exists. |
| `not_stored` | Wanted but never retrieved. This *is* a gap; retry it. |
| `thin_or_empty_pages` | Fetched, but under `CRAWL_MIN_WORDS` of text. Stored as records, withheld from retrieval so navigation stubs do not dilute the evidence pool. |
| `pages_by_content_type` | Publications, blogs, podcasts and so on, as typed from their URLs. |

If a whole section is absent, it was probably never linked and never advertised in a
sitemap. Add its sitemap to `CRAWL_EXTRA_SITEMAPS`, or seed it directly:

```python
from crawler.crawler import crawl_site
crawl_site(mode="full", max_pages=500)
```

### The crawl is fetching other websites

It should not, and current versions do not. If you see `robots.txt loaded for
https://www.rand.org` or certificate errors from `worldbank.org`, the database was built
by a version that followed PDF links regardless of host: a Takshashila blog post citing
four external reports pulled in four more hosts, each with its own robots.txt, TLS
configuration and timeouts.

Check and clean:

```bash
python scripts/manage.py verify              # look at off_site_pages_stored
python scripts/manage.py prune-external --dry-run
python scripts/manage.py prune-external
python scripts/manage.py build-kb            # rebuild chunks and vectors afterwards
```

The crawler now records external PDFs as citations on the page that referenced them, and
downloads nothing from another host. To include a subdomain deliberately, list it in
`CRAWL_ALLOWED_HOSTS`.

### Errors from hosts you never asked to crawl

`SSLCertVerificationError`, `ConnectTimeout` and `TooManyRedirects` against sites such as
`rand.org`, `cpcb.nic.in` or `pakistancode.gov.pk` are symptoms of the same problem: those
hosts were never meant to be in scope. Once the crawl is confined, they disappear. None of
them indicates a fault in your machine or in the crawler's networking.

### Content plan entries became vague ("Upcoming research meeting")

Fixed. The optional "Rephrase with the model" step was rewriting specific, actionable entries
("Promote: [Research++] Brainstorming India's leverage options against China") into bland ones.
A guardrail now rejects any rewrite that drops the action prefix (Promote/Explainer/Recap),
introduces a vague placeholder, or loses specifics — the detailed rules-based text is kept
whenever the rewrite would weaken it.

### RAG Search shows references that do not match the question

Fixed. The citation list now shows only the sources the answer actually cites, renumbered so
the [S#] markers and the list stay aligned. Retrieved-but-unused chunks are no longer displayed.

### RAG Search answer is a numbered document outline ("1.1.2 … 1.1.56")

Fixed. Some policy PDFs use numbered sections (1.1.2, 1.1.3 …) and a model could dump the
whole outline. Section numbers are now stripped in three places: the chunker (so the store is
clean — run `build-kb` once to clean existing chunks), the context builder (so the model never
sees them), and a detector in `format_answer` that recognises an outline-dominated answer and
returns a short message pointing to the cited sources instead. Bare years like "2024" are kept.

### RAG Search answer is a wall of repeated characters ("2.2.2.2…")

Fixed. Extracted PDF text sometimes carried table-of-contents dotted leaders and long
section-number runs; weaker models latched onto the pattern and repeated it. The context is
now cleaned of this noise before the model sees it (in `build_context`), the chunker strips it
at chunk time, and a safety net in `format_answer` replaces any degenerate generation with a
short message pointing to the cited sources. Re-run `build-kb` to clean existing chunks.

### RAG Search or Universal Search shows "argument of type 'LLMResponse' is not a container"

Fixed. The answer formatter was accidentally handed the whole LLM response object instead of
its text. It now formats `response.text`. No action needed beyond updating the code.

### Raw "<div ...>" tags appear in cards (Universal Search, crawled pages, analytics)

Fixed at the source. Card HTML was indented, and Streamlit's Markdown renderer treats indented
lines as a code block — so it showed the tags literally. The card builder now emits
unindented HTML. No action needed beyond updating the code.

### A section shows "name '...' is not defined" or raw "</div>" in text

Two fixes address this. Missing-import crashes (e.g. Universal Search) are resolved in the
section modules. HTML fragments leaking into LinkedIn post titles are stripped at ingest and,
for data already stored, by the repair command:

```bash
python scripts/manage.py repair    # also cleans HTML fragments from post titles
```

### Text shows "â€" or other garbled characters (mojibake)

An earlier version decoded some UTF-8 pages as Latin-1, so an em-dash became "â€”".
The fetcher no longer does this. To clean a database built before the fix, without re-crawling:

```bash
python scripts/manage.py repair            # fixes titles, bodies, summaries, news, authors
python scripts/manage.py repair --dry-run  # preview first, if you prefer
```

The same command clears the author fields that held emails, job titles or "Admin" rather
than a person's name — the values that used to clutter the Knowledge Base author filter.

### torchvision / transformers tracebacks on startup

Harmless. Streamlit's file watcher was importing transformers' vision models to inspect
them. The watcher is now set to poll mode, which stops it. If you still see them, confirm
`.streamlit/config.toml` has `fileWatcherType = "poll"`.

### A source returns nothing / how to add or disable a source

Ingestion sources live in a catalogue. List them with `python scripts/manage.py sources`.
To edit, write the defaults to disk and change the JSON:

```bash
python scripts/manage.py sources --write-catalogue   # creates data/sources.json
```

Set `"enabled": false` to turn a source off, or add a new entry. Only sources whose `type`
matches a registered connector (`rss`, `arxiv`, `github_releases`, `rest`, `newsapi`, `html`)
are loaded; others are skipped with a warning. A source that fails at ingestion time logs a
warning and returns nothing — it never stops the other sources.

GitHub Releases and NewsAPI need keys for full function: set `GITHUB_TOKEN` (higher rate
limit; works without it) and `NEWS_API_KEY` (NewsAPI is skipped entirely without it).

### Some news feeds return nothing

PIB and PRS reject non-browser clients or have moved their feeds. The default feed list has
been updated and the fetcher now retries with a browser user-agent. Add or change feeds with
`NEWS_RSS_FEEDS` in `.env`.

### `pypdf` fills the log with errors

Real-world government PDFs are frequently malformed, and pypdf reports every unusual font
encoding and cross-reference. These are silenced now; the extracted text is unaffected. Set
`TCIP_VERBOSE_LIBS=1` to see them again.

### `PDF parsing failed: cryptography>=3.1 is required for AES algorithm`

An encrypted PDF. Install the optional dependency and re-crawl those files:

```bash
pip install cryptography
```

### The site needs JavaScript to render

Set `CRAWL_USE_PLAYWRIGHT=true`, then `pip install playwright && playwright install chromium`.
This is slow, so leave it off unless `verify` shows many thin pages that look full in a browser.

---

## Retrieval and answers

### "No supporting evidence found." for something you know is published

Three possible causes, in order of likelihood:

1. **The site has not been crawled yet.** Check `python scripts/manage.py status`; if
   `pages` is 0, the knowledge base holds only calendar and LinkedIn material.
2. **Embeddings are the lexical fallback.** If `degraded_embeddings` is true, retrieval is
   matching words rather than meaning. Install `sentence-transformers` and rebuild:
   `python scripts/manage.py build-kb`.
3. **The evidence gate is doing its job.** The passage exists but is a weak match. This is
   deliberate: the platform refuses rather than improvising. Widen the question or lower
   `MIN_EVIDENCE_SCORE` if you are certain.

### Answers arrive as quoted passages instead of prose

No `GROQ_API_KEY` is set, so nothing is being synthesised. Add the key to `.env` and
restart. Retrieval and citations work either way.

---

## Ingestion

### `posts` looks larger than the number of posts you have

The ingest report shows both figures: `rows_processed` counts rows read across the xlsx and
the CSV, `posts` counts unique posts after merging on the LinkedIn activity URN. For the
current exports that is 1,317 rows processed into 895 unique posts.

If you suspect genuine duplicates, `python scripts/manage.py dedupe` collapses posts sharing
a title and date, keeping the row that carries metrics.

---

## Environment

### `Could not load library with AVX2 support` from faiss

Informational. FAISS fell back to the non-AVX2 build; nothing is wrong.

### Third-party logs flooding the console

They are already raised to WARNING. Set `TCIP_VERBOSE_LIBS=1` if you need them back.

### Starting again from scratch

```bash
python scripts/manage.py reset --yes    # drops the database and vector index
python scripts/manage.py init           # re-ingests data/raw
```

`data/raw` is never touched.
