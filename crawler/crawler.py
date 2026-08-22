"""Site crawler: breadth-first, incremental, resumable, and honest about what it missed.

The crawler walks every reachable page under the configured site root, seeds itself from
every sitemap it can find, downloads linked PDFs, and writes both a raw page record and a
knowledge-base document. Three properties matter for a knowledge base that has to be
trusted:

* **Completeness** — the frontier is persisted, so an interrupted crawl resumes where it
  stopped, and URLs that failed transiently are retried on later passes rather than being
  written off. `coverage_report()` compares what the sitemaps advertise against what was
  actually stored, so gaps are visible instead of silent.
* **Incrementality** — a page whose content hash is unchanged is touched, not rewritten,
  and its chunks are left alone.
* **Provenance** — every stored page keeps its canonical URL, discovery route, crawl run,
  HTTP status, and the date recovered from its slug where the markup carried none.
"""
from __future__ import annotations

import gzip
import re
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from config.settings import settings
from crawler.documents import build_pdf_record
from crawler.extractor import ExtractedPage, extract_page, normalise_url, same_site
from crawler.fetcher import Fetcher, HostUnavailable
from crawler.robots import RobotsPolicy
from database import db
from utils.dates import now_local
from utils.logging_utils import get_logger

log = get_logger(__name__)

SKIP_SUFFIXES = (
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".css", ".js", ".zip",
    ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".mp3", ".mp4", ".mov", ".avi",
    ".woff", ".woff2", ".ttf", ".eot", ".rss", ".atom",
)
SKIP_PATTERNS = (
    "/wp-admin", "/wp-login", "/wp-json", "/feed", "/cart", "/checkout", "/login", "/logout",
    "?share=", "?replytocom=", "/tag/page/", "/author/page/", "mailto:", "tel:",
)
COMMON_SITEMAPS = (
    "/sitemap.xml",
    "/sitemap_index.xml",
    "/sitemap-index.xml",
    "/wp-sitemap.xml",
    "/sitemap.xml.gz",
    "/sitemap/sitemap-index.xml",
)
LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.IGNORECASE)


class SiteCrawler:
    def __init__(
        self,
        root: Optional[str] = None,
        max_pages: Optional[int] = None,
        fetch_pdfs: Optional[bool] = None,
        progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        resume: Optional[bool] = None,
    ):
        self.root = normalise_url(root or settings.site_root)
        self.allowed_hosts = _allowed_hosts(self.root)
        self.max_pages = max_pages or settings.crawl_max_pages
        self.fetch_pdfs = settings.crawl_fetch_pdfs if fetch_pdfs is None else fetch_pdfs
        self.resume = settings.crawl_resume if resume is None else resume
        self.progress = progress
        self.robots = RobotsPolicy()
        self.fetcher = Fetcher(delay=self.robots.crawl_delay(self.root))
        self.run_id = uuid.uuid4().hex[:12]
        self.seen: Set[str] = set()
        self.stored_pdfs: Set[str] = set()
        self.external_references: Set[str] = set()
        self.sitemap_urls: List[str] = []
        self.aborted: Optional[str] = None
        self.stats = {
            "seen": 0,
            "new": 0,
            "changed": 0,
            "unchanged": 0,
            "failed": 0,
            "gone": 0,
            "pdfs": 0,
            "thin": 0,
            "skipped_robots": 0,
            "retried_ok": 0,
            "external_pdfs_skipped": 0,
            "off_site_blocked": 0,
        }

    # ----------------------------------------------------------- utilities --
    def _should_visit(self, url: str) -> bool:
        lowered = url.lower().split("?")[0]
        if any(lowered.endswith(suffix) for suffix in SKIP_SUFFIXES):
            return False
        if any(pattern in url.lower() for pattern in SKIP_PATTERNS):
            return False
        return self._in_scope(url)

    def _in_scope(self, url: str) -> bool:
        """Is this URL on the site we were asked to crawl?"""
        return _host_of(url) in self.allowed_hosts

    def _emit(self, message: str) -> None:
        if self.progress:
            payload = {"run_id": self.run_id, "message": message, **self.stats}
            try:
                self.progress(payload)
            except Exception:  # a progress callback must never break a crawl
                pass

    # ------------------------------------------------------------ sitemaps --
    def discover_sitemaps(self) -> List[str]:
        """robots.txt first, then the conventional locations."""
        candidates: List[str] = list(self.robots.sitemaps(self.root))
        candidates.extend(settings.crawl_extra_sitemaps)
        base = self.root.rstrip("/")
        candidates.extend(f"{base}{path}" for path in COMMON_SITEMAPS)
        return list(dict.fromkeys(candidates))

    def _read_sitemap(self, url: str, depth: int = 0, seen: Optional[Set[str]] = None) -> List[str]:
        """Read a sitemap or sitemap index, following nested indexes and gzip."""
        seen = seen if seen is not None else set()
        if depth > 3 or url in seen:
            return []
        seen.add(url)

        result = self.fetcher.fetch(url)
        if not result.ok:
            return []

        text = result.text
        if not text and result.content:
            try:
                text = gzip.decompress(result.content).decode("utf-8", "ignore")
            except (OSError, gzip.BadGzipFile, ValueError):
                text = result.content.decode("utf-8", "ignore")
        if not text or "<loc" not in text.lower():
            return []

        urls: List[str] = []
        for location in LOC_RE.findall(text):
            location = location.strip()
            lowered = location.lower().split("?")[0]
            if lowered.endswith((".xml", ".xml.gz")):
                urls.extend(self._read_sitemap(location, depth + 1, seen))
            else:
                candidate = normalise_url(location)
                if self._should_visit(candidate):
                    urls.append(candidate)
        if urls:
            log.info("Sitemap %s yielded %s URLs", url, len(urls))
        return urls

    def _seed_urls(self) -> List[str]:
        seeds = [self.root]
        for sitemap in self.discover_sitemaps():
            found = self._read_sitemap(sitemap)
            self.sitemap_urls.extend(found)
            seeds.extend(found)
        self.sitemap_urls = list(dict.fromkeys(self.sitemap_urls))
        if self.sitemap_urls:
            log.info("Sitemaps advertise %s unique URLs", len(self.sitemap_urls))
        else:
            log.info("No sitemap found; the crawl will rely on link discovery from %s", self.root)
        return list(dict.fromkeys(seeds))

    # ------------------------------------------------------------ frontier --
    def _queue_urls(self, urls: Sequence[str], source: str, referrer: Optional[str] = None, depth: int = 0) -> None:
        timestamp = now_local().isoformat()
        rows = [
            (url, depth, timestamp, source, referrer, "queued", self.run_id)
            for url in dict.fromkeys(urls)
            if self._should_visit(url)
        ]
        if not rows:
            return
        db.executemany(
            """INSERT INTO crawl_frontier(url, depth, discovered_at, source, referrer, state, run_id)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(url) DO NOTHING""",
            rows,
        )

    def _next_batch(self, limit: int = 50) -> List[Dict[str, Any]]:
        return db.rows_to_dicts(
            db.query(
                "SELECT url, depth, referrer FROM crawl_frontier WHERE state = 'queued' ORDER BY depth, rowid LIMIT ?",
                (limit,),
            )
        )

    def _mark(self, url: str, state: str, error: Optional[str] = None) -> None:
        db.execute(
            """UPDATE crawl_frontier
               SET state = ?, attempts = attempts + 1, last_error = ?, last_attempt_at = ?, run_id = ?
               WHERE url = ?""",
            (state, error, now_local().isoformat(), self.run_id, url),
        )

    def _pending_count(self) -> int:
        return int(db.scalar("SELECT COUNT(*) FROM crawl_frontier WHERE state = 'queued'"))

    # --------------------------------------------------------------- crawl --
    def crawl(self, mode: str = "incremental", start_urls: Optional[List[str]] = None) -> Dict[str, Any]:
        db.init_db()
        started = now_local().isoformat()
        db.execute(
            "INSERT OR REPLACE INTO crawl_runs(run_id, started_at, mode) VALUES (?,?,?)",
            (self.run_id, started, mode),
        )

        if mode == "full" or not self.resume:
            db.execute("DELETE FROM crawl_frontier")
        else:
            # Anything left failed on a previous run is worth one more attempt.
            db.execute("UPDATE crawl_frontier SET state = 'queued' WHERE state = 'failed' AND attempts < 4")

        pending_before = self._pending_count()
        if start_urls:
            self._queue_urls([normalise_url(url) for url in start_urls], source="seed")
        elif pending_before == 0:
            self._queue_urls(self._seed_urls(), source="sitemap")
        else:
            log.info("Resuming a previous crawl: %s URLs still queued", pending_before)
            self.sitemap_urls = [row["url"] for row in db.query("SELECT url FROM crawl_frontier WHERE source = 'sitemap'")]

        pdf_queue: List[Tuple[str, str]] = []
        try:
            self._drain(mode, pdf_queue)
            self._retry_failures(mode, pdf_queue)
            self._fetch_pdfs(pdf_queue, mode)
        except HostUnavailable as exc:
            self.aborted = str(exc)
            log.error("Crawl stopped: %s", exc)
        finally:
            self._rebuild_link_graph()
            finished = now_local().isoformat()
            notes = dict(self.stats)
            notes["network"] = dict(self.fetcher.stats)
            notes["sitemap_urls"] = len(self.sitemap_urls)
            notes["queued_remaining"] = self._pending_count()
            if self.aborted:
                notes["aborted"] = self.aborted
            db.execute(
                """UPDATE crawl_runs
                   SET finished_at=?, pages_seen=?, pages_new=?, pages_changed=?, pages_failed=?, notes=?
                   WHERE run_id=?""",
                (
                    finished,
                    self.stats["seen"],
                    self.stats["new"],
                    self.stats["changed"],
                    self.stats["failed"],
                    db.dumps(notes),
                    self.run_id,
                ),
            )
            db.set_state("last_crawl", {"run_id": self.run_id, "finished_at": finished, **self.stats})
            db.record_job("crawl", "partial" if self.aborted else "success", db.dumps(notes), started_at=started)
            self.fetcher.close()
            log.info("Crawl %s finished: %s", self.run_id, self.stats)

        return {
            "run_id": self.run_id,
            "mode": mode,
            "started_at": started,
            "finished_at": now_local().isoformat(),
            "aborted": self.aborted,
            "queued_remaining": self._pending_count(),
            "network": dict(self.fetcher.stats),
            **self.stats,
        }

    def _drain(self, mode: str, pdf_queue: List[Tuple[str, str]]) -> None:
        """Work the frontier until it empties or the page budget is spent."""
        while self.stats["seen"] < self.max_pages:
            batch = self._next_batch()
            if not batch:
                return
            for item in batch:
                if self.stats["seen"] >= self.max_pages:
                    log.info("Page budget of %s reached; %s URLs remain queued", self.max_pages, self._pending_count())
                    return
                self._process(item["url"], item.get("depth") or 0, item.get("referrer"), mode, pdf_queue)

    def _process(self, url: str, depth: int, referrer: Optional[str], mode: str, pdf_queue: List[Tuple[str, str]]) -> None:
        url = normalise_url(url)
        if url in self.seen:
            self._mark(url, "done")
            return
        self.seen.add(url)

        if not self._should_visit(url):
            self._mark(url, "skipped")
            return
        if not self.robots.can_fetch(url):
            self.stats["skipped_robots"] += 1
            self._mark(url, "skipped", "disallowed by robots.txt")
            return

        existing = db.query_one(
            "SELECT content_hash, first_crawled, http_etag FROM pages WHERE url = ?", (url,)
        ) if _has_column("pages", "http_etag") else db.query_one(
            "SELECT content_hash, first_crawled FROM pages WHERE url = ?", (url,)
        )

        result = self.fetcher.fetch(url, render=settings.crawl_use_playwright, referrer=referrer)
        self.stats["seen"] += 1

        if result.gone:
            self.stats["gone"] += 1
            db.execute("UPDATE pages SET is_gone = 1, http_status = ?, last_crawled = ? WHERE url = ?",
                       (result.status, now_local().isoformat(), url))
            self._mark(url, "gone", f"HTTP {result.status}")
            self._emit(f"gone: {url}")
            return

        if not result.ok:
            self.stats["failed"] += 1
            self._mark(url, "failed", result.error or f"HTTP {result.status}")
            self._emit(f"failed: {url}")
            return

        if result.is_pdf:
            if self.fetch_pdfs and result.content:
                self._store_pdf(result.content, result.final_url, referrer=referrer)
            self._mark(url, "done")
            return
        if not result.is_html or not result.text:
            self._mark(url, "skipped", f"unsupported content type: {result.content_type}")
            return

        page = extract_page(result.text, result.final_url)
        changed = existing is None or existing["content_hash"] != page.content_hash
        if existing is None:
            self.stats["new"] += 1
        elif changed:
            self.stats["changed"] += 1
        else:
            self.stats["unchanged"] += 1
        if page.body_quality != "ok":
            self.stats["thin"] += 1

        self._store_page(page, status=result.status, changed=changed, depth=depth, discovered_via=referrer or "sitemap")
        self._mark(url, "done")
        self._emit(f"{'new' if existing is None else ('changed' if changed else 'unchanged')}: {url}")

        self.external_references.update(page.external_pdf_links)
        self.stats["external_pdfs_skipped"] = len(self.external_references)
        self._queue_urls(page.internal_links, source="link", referrer=url, depth=depth + 1)
        if self.fetch_pdfs:
            pdf_queue.extend((link, url) for link in page.pdf_links)

    def _retry_failures(self, mode: str, pdf_queue: List[Tuple[str, str]]) -> None:
        """Give transient failures a second and third chance before recording them."""
        for attempt in range(1, max(0, settings.crawl_retry_passes) + 1):
            failures = db.rows_to_dicts(
                db.query(
                    "SELECT url, depth, referrer FROM crawl_frontier WHERE state = 'failed' AND attempts <= ? ORDER BY rowid",
                    (attempt + 1,),
                )
            )
            if not failures:
                return
            log.info("Retry pass %s: %s URL(s) that failed earlier", attempt, len(failures))
            self._emit(f"retry pass {attempt}: {len(failures)} URL(s)")
            for item in failures:
                before = self.stats["failed"]
                self.seen.discard(item["url"])
                self._process(item["url"], item.get("depth") or 0, item.get("referrer"), mode, pdf_queue)
                if self.stats["failed"] == before:
                    self.stats["failed"] = max(0, self.stats["failed"] - 1)
                    self.stats["retried_ok"] += 1

        # Whatever is still failing is a real error, recorded once.
        timestamp = now_local().isoformat()
        rows = db.query("SELECT url, last_error FROM crawl_frontier WHERE state = 'failed'")
        if rows:
            db.executemany(
                "INSERT INTO crawl_errors(run_id, url, error, occurred_at) VALUES (?,?,?,?)",
                [(self.run_id, row["url"], row["last_error"] or "unknown error", timestamp) for row in rows],
            )

    def _fetch_pdfs(self, pdf_queue: List[Tuple[str, str]], mode: str) -> None:
        for pdf_url, referrer in dict.fromkeys(pdf_queue):
            if pdf_url in self.stored_pdfs:
                continue
            if not self._in_scope(pdf_url) and not settings.crawl_external_pdfs:
                # Following these is what turns a crawl of one site into a crawl of the
                # entire web: a single blog post citing four reports drags in four more
                # hosts, each with its own robots.txt, certificates and timeouts.
                self.external_references.add(pdf_url)
                continue
            if not self.robots.can_fetch(pdf_url):
                continue
            existing = db.query_one("SELECT content_hash FROM pages WHERE url = ?", (pdf_url,))
            if existing and mode == "incremental":
                continue
            result = self.fetcher.fetch(pdf_url, referrer=referrer)
            if result.ok and result.content:
                self._store_pdf(result.content, pdf_url, referrer=referrer)
                self._emit(f"pdf: {pdf_url}")
        if self.external_references:
            self.stats["external_pdfs_skipped"] = len(self.external_references)
            log.info(
                "%s PDF(s) hosted elsewhere were recorded as references, not downloaded",
                len(self.external_references),
            )

    def _rebuild_link_graph(self) -> None:
        """Populate inbound_links from the outbound links already stored."""
        try:
            rows = db.query("SELECT url, outbound_links, pdf_links FROM pages WHERE doc_type = 'html'")
        except Exception:
            return
        inbound: Dict[str, List[str]] = {}
        internal_links: Dict[str, List[str]] = {}
        for row in rows:
            source = row["url"]
            targets = db.loads(row["outbound_links"], []) + db.loads(row["pdf_links"], [])
            for target in targets:
                if same_site(target, self.root):
                    inbound.setdefault(normalise_url(target), []).append(source)
        for url, sources in inbound.items():
            db.execute(
                "UPDATE pages SET inbound_links = ? WHERE url = ?",
                (db.dumps(sorted(set(sources))[:50]), url),
            )
        internal_links.clear()

    # ------------------------------------------------------------ storage --
    def _store_page(self, page: ExtractedPage, status: int, changed: bool, depth: int, discovered_via: str) -> None:
        if not self._in_scope(page.url):
            self.stats["off_site_blocked"] += 1
            log.warning("Refusing to store off-site page %s", page.url)
            return
        timestamp = now_local().isoformat()
        existing = db.query_one("SELECT first_crawled FROM pages WHERE url = ?", (page.url,))
        row = {
            "url": page.url,
            "canonical_url": page.canonical_url,
            "http_status": status,
            "doc_type": "html",
            "content_type": page.content_type,
            "title": page.title,
            "meta_description": page.meta_description,
            "author": page.author,
            "authors": db.dumps(page.authors),
            "published_at": page.published_at,
            "modified_at": page.modified_at,
            "slug_date": page.slug_date,
            "category": page.category,
            "tags": db.dumps(page.tags),
            "breadcrumb": db.dumps(page.breadcrumb),
            "headings": db.dumps(page.headings),
            "body": page.body,
            "images": db.dumps(page.images),
            "pdf_links": db.dumps(page.pdf_links),
            "videos": db.dumps(page.videos),
            "outbound_links": db.dumps(page.outbound_links),
            "inbound_links": db.dumps([]),
            "entities": db.dumps(page.entities),
            "keywords": db.dumps(page.keywords),
            "themes": db.dumps(page.themes),
            "programme": page.programme,
            "language": page.language,
            "word_count": page.word_count,
            "reading_minutes": page.reading_minutes,
            "content_hash": page.content_hash,
            "body_quality": page.body_quality,
            "depth": depth,
            "discovered_via": discovered_via,
            "is_gone": 0,
            "first_crawled": existing["first_crawled"] if existing and existing["first_crawled"] else timestamp,
            "last_crawled": timestamp,
            "last_changed": timestamp if changed else None,
            "crawl_run_id": self.run_id,
        }
        db.upsert("pages", row, conflict_key="url")

        # Pages with almost no text are kept as records but withheld from retrieval:
        # they would otherwise dilute the evidence pool with navigation stubs.
        if page.word_count < settings.crawl_min_words:
            db.execute("DELETE FROM documents WHERE uuid = ?", (f"page::{page.canonical_url or page.url}",))
            return

        document = {
            "uuid": f"page::{page.canonical_url or page.url}",
            "source_type": "website",
            "source_id": page.url,
            "url": page.url,
            "title": page.title,
            "summary": page.summary,
            "body": page.body,
            "author": page.author,
            "programme": page.programme,
            # Keep department consistent with the URL-derived content type: an op-ed page is
            # marked department='OpEd' so it is counted, filtered and retrieved as an op-ed
            # everywhere (dashboard, op-ed count, planner evidence), not just where content_type
            # happens to be inspected.
            "department": "OpEd" if page.content_type == "OpEd" else page.category,
            "content_type": page.content_type,
            "quality": page.body_quality,
            "themes": db.dumps(page.themes),
            "keywords": db.dumps(page.keywords),
            "entities": db.dumps(page.entities),
            "created_at": page.published_at or page.slug_date,
            "modified_at": page.modified_at,
            "ingested_at": timestamp,
            "content_hash": page.content_hash,
            "metadata": db.dumps(
                {
                    "word_count": page.word_count,
                    "reading_minutes": page.reading_minutes,
                    "content_type": page.content_type,
                    "authors": page.authors,
                    "tags": page.tags,
                    "breadcrumb": page.breadcrumb,
                    "headings": page.headings[:20],
                    "images": page.images[:10],
                    "videos": page.videos,
                    "pdf_links": page.pdf_links,
                    "cited_external_pdfs": page.external_pdf_links[:25],
                    "outbound_links": page.outbound_links[:25],
                    "canonical_url": page.canonical_url,
                    "slug_date": page.slug_date,
                    "depth": depth,
                    "crawl_run_id": self.run_id,
                }
            ),
        }
        db.upsert("documents", document, conflict_key="uuid")

    def _store_pdf(self, content: bytes, url: str, referrer: Optional[str]) -> None:
        if url in self.stored_pdfs:
            return
        if not self._in_scope(url) and not settings.crawl_external_pdfs:
            self.stats["off_site_blocked"] += 1
            return
        self.stored_pdfs.add(url)
        record = build_pdf_record(content, url, referrer=referrer)
        timestamp = now_local().isoformat()
        from crawler.extractor import content_type_from_url, date_from_url, programme_from_url

        db.upsert(
            "pages",
            {
                "url": url,
                "canonical_url": url,
                "http_status": 200,
                "doc_type": "pdf",
                "content_type": content_type_from_url(url) or "Publication",
                "title": record["title"],
                "meta_description": record["meta_description"],
                "author": record["author"],
                "authors": db.dumps([record["author"]] if record["author"] else []),
                "published_at": date_from_url(url),
                "slug_date": date_from_url(url),
                "body": record["body"],
                "keywords": db.dumps(record["keywords"]),
                "themes": db.dumps(record["themes"]),
                "entities": db.dumps(record["entities"]),
                "word_count": record["word_count"],
                "reading_minutes": record["reading_minutes"],
                "content_hash": record["content_hash"],
                "body_quality": "ok" if record.get("extraction_ok") else "empty",
                "first_crawled": timestamp,
                "last_crawled": timestamp,
                "crawl_run_id": self.run_id,
                "tags": db.dumps([]),
                "breadcrumb": db.dumps([]),
                "headings": db.dumps([]),
                "images": db.dumps([]),
                "pdf_links": db.dumps([]),
                "videos": db.dumps([]),
                "outbound_links": db.dumps([]),
                "inbound_links": db.dumps([referrer] if referrer else []),
                "language": "en",
                "programme": programme_from_url(url),
                "is_gone": 0,
            },
            conflict_key="url",
        )
        if record["word_count"] >= settings.crawl_min_words:
            db.upsert(
                "documents",
                {
                    "uuid": f"pdf::{url}",
                    "source_type": "pdf",
                    "source_id": url,
                    "url": url,
                    "title": record["title"],
                    "summary": record["summary"],
                    "body": record["body"],
                    "author": record["author"],
                    "programme": programme_from_url(url),
                    "department": "OpEd" if (content_type_from_url(url) == "OpEd") else None,
                    "content_type": content_type_from_url(url) or "Publication",
                    "quality": "ok",
                    "themes": db.dumps(record["themes"]),
                    "keywords": db.dumps(record["keywords"]),
                    "entities": db.dumps(record["entities"]),
                    "created_at": date_from_url(url),
                    "modified_at": None,
                    "ingested_at": timestamp,
                    "content_hash": record["content_hash"],
                    "metadata": db.dumps(
                        {
                            "pages": record.get("pages"),
                            "stored_path": record.get("stored_path"),
                            "referrer": referrer,
                            "extraction_ok": record.get("extraction_ok"),
                            "word_count": record["word_count"],
                            "crawl_run_id": self.run_id,
                        }
                    ),
                },
                conflict_key="uuid",
            )
        self.stats["pdfs"] += 1
        if not record.get("extraction_ok"):
            db.execute(
                "INSERT INTO crawl_errors(run_id, url, error, occurred_at) VALUES (?,?,?,?)",
                (self.run_id, url, "PDF text extraction returned nothing (likely a scanned file)", timestamp),
            )


def _host_of(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).netloc.lower().replace("www.", "")


def _allowed_hosts(root: str) -> Set[str]:
    hosts = {_host_of(root)}
    for host in settings.crawl_allowed_hosts:
        hosts.add(host.lower().strip().replace("www.", ""))
    return {host for host in hosts if host}


def prune_external(root: Optional[str] = None, dry_run: bool = False) -> Dict[str, Any]:
    """Remove anything stored from a host other than the site being crawled.

    An earlier version followed PDF links regardless of host, so a database may hold
    hundreds of third-party reports. They are not Takshashila's work and they distort
    every count, chart and answer drawn from the knowledge base.
    """
    db.init_db()
    allowed = _allowed_hosts(normalise_url(root or settings.site_root))
    victims: List[str] = []
    for row in db.query("SELECT url FROM pages"):
        if _host_of(row["url"]) not in allowed:
            victims.append(row["url"])

    documents = [
        row["uuid"]
        for row in db.query("SELECT uuid, url FROM documents WHERE url IS NOT NULL")
        if _host_of(row["url"]) not in allowed
    ]
    hosts = sorted({_host_of(url) for url in victims})

    if dry_run:
        return {"would_remove_pages": len(victims), "would_remove_documents": len(documents), "hosts": hosts}

    for url in victims:
        db.execute("DELETE FROM pages WHERE url = ?", (url,))
        db.execute("DELETE FROM crawl_frontier WHERE url = ?", (url,))
    for uuid_value in documents:
        db.execute(
            "DELETE FROM embeddings WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE doc_uuid = ?)",
            (uuid_value,),
        )
        db.execute("DELETE FROM chunks WHERE doc_uuid = ?", (uuid_value,))
        db.execute("DELETE FROM documents WHERE uuid = ?", (uuid_value,))

    log.info("Pruned %s off-site page(s) and %s document(s) across %s host(s)", len(victims), len(documents), len(hosts))
    return {
        "removed_pages": len(victims),
        "removed_documents": len(documents),
        "hosts": hosts,
        "note": "Re-chunk and rebuild embeddings so the vector index matches the database.",
    }


def _has_column(table: str, column: str) -> bool:
    try:
        return column in {row["name"] for row in db.query(f"PRAGMA table_info({table})")}
    except Exception:
        return False


# ------------------------------------------------------------------- API --
def crawl_site(
    mode: str = "incremental",
    max_pages: Optional[int] = None,
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    resume: Optional[bool] = None,
    root: Optional[str] = None,
) -> Dict[str, Any]:
    """Entry point used by the dashboard, the scheduler and the CLI."""
    crawler = SiteCrawler(root=root, max_pages=max_pages, progress=progress, resume=resume)
    return crawler.crawl(mode=mode)


def resume_crawl(
    max_pages: Optional[int] = None,
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    root: Optional[str] = None,
) -> Dict[str, Any]:
    """Continue a crawl that was interrupted, without re-reading the sitemaps."""
    return crawl_site(mode="incremental", max_pages=max_pages, progress=progress, resume=True, root=root)


def retry_failed(max_pages: Optional[int] = None, root: Optional[str] = None) -> Dict[str, Any]:
    """Re-queue every URL that failed and work through them again."""
    db.init_db()
    db.execute("UPDATE crawl_frontier SET state = 'queued', attempts = 0 WHERE state = 'failed'")
    return crawl_site(mode="incremental", max_pages=max_pages, resume=True, root=root)


def coverage_report(root: Optional[str] = None) -> Dict[str, Any]:
    """Compare what the sitemap advertised with what is actually stored."""
    db.init_db()
    allowed = _allowed_hosts(normalise_url(root or settings.site_root))
    frontier_total = int(db.scalar("SELECT COUNT(*) FROM crawl_frontier"))
    states = {
        row["state"]: row["count"]
        for row in db.query("SELECT state, COUNT(*) AS count FROM crawl_frontier GROUP BY state")
    }
    stored_pages = int(db.scalar("SELECT COUNT(*) FROM pages WHERE doc_type = 'html' AND COALESCE(is_gone,0) = 0"))
    stored_pdfs = int(db.scalar("SELECT COUNT(*) FROM pages WHERE doc_type = 'pdf'"))
    documents = int(db.scalar("SELECT COUNT(*) FROM documents WHERE source_type IN ('website','pdf')"))
    thin = int(db.scalar("SELECT COUNT(*) FROM pages WHERE body_quality IN ('thin','empty')"))
    # "Not stored" means content the crawler wanted but did not get. URLs that the site
    # itself reports as gone, or that we deliberately skipped, are not coverage gaps.
    missing = db.rows_to_dicts(
        db.query(
            """SELECT f.url, f.state, f.attempts, f.last_error
               FROM crawl_frontier f
               LEFT JOIN pages p ON p.url = f.url
               WHERE p.url IS NULL AND f.state NOT IN ('skipped', 'gone')
               ORDER BY f.state, f.url
               LIMIT 200"""
        )
    )
    gone = int(db.scalar("SELECT COUNT(*) FROM crawl_frontier WHERE state = 'gone'"))
    by_type = {
        row["content_type"] or "Unclassified": row["count"]
        for row in db.query(
            "SELECT content_type, COUNT(*) AS count FROM pages WHERE COALESCE(is_gone,0)=0 GROUP BY content_type ORDER BY count DESC"
        )
    }
    off_site = [row["url"] for row in db.query("SELECT url FROM pages") if _host_of(row["url"]) not in allowed]
    return {
        "off_site_pages_stored": len(off_site),
        "off_site_hosts": sorted({_host_of(url) for url in off_site})[:20],
        "frontier_total": frontier_total,
        "frontier_states": states,
        "stored_pages": stored_pages,
        "stored_pdfs": stored_pdfs,
        "documents_from_site": documents,
        "thin_or_empty_pages": thin,
        "gone_urls": gone,
        "pages_by_content_type": by_type,
        "not_stored": missing,
        "not_stored_count": len(missing),
    }


def recent_runs(limit: int = 10) -> List[Dict[str, Any]]:
    return db.rows_to_dicts(db.query("SELECT * FROM crawl_runs ORDER BY started_at DESC LIMIT ?", (limit,)))


def recent_errors(limit: int = 50) -> List[Dict[str, Any]]:
    return db.rows_to_dicts(db.query("SELECT * FROM crawl_errors ORDER BY occurred_at DESC LIMIT ?", (limit,)))


if __name__ == "__main__":  # pragma: no cover
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Crawl the Takshashila website")
    parser.add_argument("--mode", choices=["full", "incremental"], default="incremental")
    parser.add_argument("--max-pages", type=int, default=None)
    parser.add_argument("--no-resume", action="store_true")
    arguments = parser.parse_args()
    print(json.dumps(crawl_site(mode=arguments.mode, max_pages=arguments.max_pages, resume=not arguments.no_resume), indent=2))
