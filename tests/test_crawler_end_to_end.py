"""End-to-end crawl against a fixture website served on localhost.

This exercises the parts that cannot be checked with static HTML: sitemap indexes,
link discovery, retry passes after a dropped connection, 404 handling, PDF collection,
the persisted frontier, and the coverage report.
"""
from __future__ import annotations

import http.server
import socketserver
import threading
from pathlib import Path

import pytest

from database import db

PDF_BYTES = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)

PAGES = {
    "/": """<html><head><title>Takshashila Institution</title></head><body>
        <nav><a href="/about">About</a></nav>
        <main><h1>Home</h1><p>The institution researches public policy across technology and strategy.</p>
        <a href="/content/blogs/20251114-The-Tussle-Over-Nexperia.html">Nexperia</a>
        <a href="/content/notes/20240102-Link-Only-Note.html">A note reachable only by link</a>
        </main></body></html>""",
    "/about": """<html><head><title>About</title></head><body><main><h1>About</h1>
        <p>Takshashila is an independent centre for research and education in public policy,
        working on strategic studies, technology policy and geospatial capability across India.
        Its programmes train professionals in policy analysis and produce research on questions
        that sit between technology and statecraft, from semiconductor supply chains to the
        governance of space and geospatial data.</p>
        <p>The institution runs graduate certificate programmes, publishes discussion documents
        and briefs, and convenes practitioners from government, industry and academia.</p>
        </main></body></html>""",
    "/content/publications/20230601-Biological-Weapons-Convention.html": """<html><head>
        <title>The Biological Weapons Convention at fifty</title>
        <link rel="canonical" href="/content/publications/20230601-Biological-Weapons-Convention.html">
        <meta name="description" content="A discussion document on verification under the Convention.">
        </head><body><article><h1>The Biological Weapons Convention at fifty</h1>
        <p>By Shambhavi Naik and Aditya Ramanathan</p>
        <p>The Convention lacks a verification mechanism, which India has raised repeatedly at review
        conferences. This document sets out three options for strengthening compliance without
        reopening the treaty text itself.</p>
        <p>Biosecurity capacity in India remains concentrated in a small number of institutions,
        and the absence of a national biorisk register means that laboratory oversight is uneven
        across states. A verification protocol would require declarations of dual-use facilities,
        routine visits, and an investigative mechanism triggered by member states.</p>
        <p>India has consistently supported a legally binding protocol while resisting intrusive
        inspection of its pharmaceutical manufacturing base. That position is defensible, but it
        constrains what New Delhi can propose at the review conference without appearing to argue
        against the very transparency it seeks from others.</p>
        <a href="/files/bwc-brief.pdf">Download the brief</a>
        </article></body></html>""",
    "/content/blogs/20251114-The-Tussle-Over-Nexperia.html": """<html><head>
        <title>The tussle over Nexperia</title></head><body><article>
        <h1>The tussle over Nexperia</h1>
        <p>By Pranay Kotasthane</p>
        <p>The dispute over Nexperia shows how semiconductor supply chains have become an
        instrument of statecraft. Export controls on legacy chips affect India's automotive sector
        directly, and the semiconductor mission will have to plan for that exposure. Legacy nodes
        are not glamorous, but they are where the automotive and industrial demand actually sits,
        and they are the nodes over which export controls now bite hardest.</p>
        <p>For India the practical question is inventory policy rather than fabrication capacity.
        Buffer stocks, qualified second sources and a clearer view of tier-two supplier exposure
        would do more in the next two years than any announcement about a new fabrication plant.</p>
        <iframe src="https://www.youtube.com/embed/xyz"></iframe>
        <p>Sources: <a href="http://localhost:PORT/files/worldbank-report.pdf">World Bank report (PDF)</a>
        and <a href="http://localhost:PORT/external-analysis">an external analysis</a>.</p>
        </article></body></html>""",
    "/content/notes/20240102-Link-Only-Note.html": """<html><head><title>A note reachable only by link</title>
        </head><body><article><h1>Link-only note</h1>
        <p>This note is absent from the sitemap and can be found only by following links, which is
        exactly the case a sitemap-only crawler misses. It concerns geospatial data policy and the
        role of remote sensing in district administration.</p></article></body></html>""",
    "/content/blogs/20260101-Flaky-Page.html": """<html><head><title>A page that fails twice</title>
        </head><body><article><h1>Flaky page</h1>
        <p>This page drops the connection on the first two attempts and then answers normally, which
        is the behaviour a crawler has to survive when a firewall resets long-lived sockets during a
        sustained crawl of several hundred pages.</p></article></body></html>""",
    "/menu": "<html><head><title>Menu</title></head><body><nav><a href='/about'>About</a></nav></body></html>",
}

SITEMAP_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>{base}/sitemap-pages.xml</loc></sitemap>
  <sitemap><loc>{base}/sitemap-posts.xml</loc></sitemap>
</sitemapindex>"""

SITEMAP_PAGES = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{base}/</loc></url>
  <url><loc>{base}/about</loc></url>
  <url><loc>{base}/menu</loc></url>
  <url><loc>{base}/deleted-page</loc></url>
</urlset>"""

SITEMAP_POSTS = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{base}/content/publications/20230601-Biological-Weapons-Convention.html</loc></url>
  <url><loc>{base}/content/blogs/20251114-The-Tussle-Over-Nexperia.html</loc></url>
  <url><loc>{base}/content/blogs/20260101-Flaky-Page.html</loc></url>
</urlset>"""


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    flaky_hits = 0
    hosts_seen: set = set()
    external_hits = 0

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - required by BaseHTTPRequestHandler
        base = f"http://{self.headers.get('Host')}"
        path = self.path.split("?")[0]
        FixtureHandler.hosts_seen.add(self.headers.get("Host", ""))

        if path == "/robots.txt":
            body = f"User-agent: *\nDisallow: /private\nCrawl-delay: 0\nSitemap: {base}/sitemap.xml\n"
            return self._send(body.encode(), "text/plain")
        if path == "/sitemap.xml":
            return self._send(SITEMAP_INDEX.format(base=base).encode(), "application/xml")
        if path == "/sitemap-pages.xml":
            return self._send(SITEMAP_PAGES.format(base=base).encode(), "application/xml")
        if path == "/sitemap-posts.xml":
            return self._send(SITEMAP_POSTS.format(base=base).encode(), "application/xml")
        if path == "/files/bwc-brief.pdf":
            return self._send(PDF_BYTES, "application/pdf")
        if path in ("/files/worldbank-report.pdf", "/external-analysis"):
            # Reached only if the crawler wandered off the site it was asked to crawl.
            FixtureHandler.external_hits += 1
            content = "application/pdf" if path.endswith(".pdf") else "text/html"
            return self._send(PDF_BYTES if path.endswith(".pdf") else b"<html><body><p>External</p></body></html>", content)
        if path == "/deleted-page":
            return self._send(b"gone", "text/html", status=404)

        if path == "/content/blogs/20260101-Flaky-Page.html":
            FixtureHandler.flaky_hits += 1
            if FixtureHandler.flaky_hits <= 2:
                # Drop the connection the way a WAF does: no response at all.
                self.close_connection = True
                try:
                    self.connection.shutdown(2)
                    self.connection.close()
                except OSError:
                    pass
                return

        if path in PAGES:
            return self._send(PAGES[path].encode(), "text/html; charset=utf-8")
        return self._send(b"not found", "text/html", status=404)

    def log_message(self, *args):  # silence the default stderr logging
        return


@pytest.fixture()
def fixture_site():
    FixtureHandler.flaky_hits = 0
    FixtureHandler.external_hits = 0
    FixtureHandler.hosts_seen = set()
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FixtureHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    for key, value in list(PAGES.items()):
        PAGES[key] = value.replace("localhost:PORT", f"localhost:{port}")
    yield f"http://{host}:{port}"
    server.shutdown()
    server.server_close()


@pytest.fixture()
def temp_database(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "crawl.sqlite3")
    monkeypatch.setattr(settings, "doc_dir", tmp_path / "documents")
    (tmp_path / "documents").mkdir(exist_ok=True)
    monkeypatch.setattr(settings, "crawl_delay_seconds", 0.0)
    monkeypatch.setattr(settings, "crawl_backoff_base", 0.05)
    monkeypatch.setattr(settings, "crawl_backoff_max", 0.2)
    monkeypatch.setattr(settings, "crawl_circuit_cooldown", 0.1)
    monkeypatch.setattr(settings, "crawl_timeout", 5)
    monkeypatch.setattr(settings, "crawl_max_retries", 3)
    monkeypatch.setattr(settings, "crawl_dns_retries", 2)
    db.close_connection()
    db.init_db(tmp_path / "crawl.sqlite3")
    yield
    db.close_connection()


def test_full_crawl_of_a_fixture_site(fixture_site, temp_database):
    from crawler.crawler import SiteCrawler, coverage_report

    crawler = SiteCrawler(root=fixture_site, max_pages=100)
    result = crawler.crawl(mode="full")

    assert result["aborted"] is None
    assert result["failed"] == 0, f"unexpected failures: {result}"

    stored = {row["url"] for row in db.query("SELECT url FROM pages WHERE doc_type = 'html'")}
    for path in (
        "/about",
        "/content/publications/20230601-Biological-Weapons-Convention.html",
        "/content/blogs/20251114-The-Tussle-Over-Nexperia.html",
        "/content/blogs/20260101-Flaky-Page.html",
    ):
        expected = f"{fixture_site}{path}"
        assert expected in stored, f"{expected} was not stored. Stored: {sorted(stored)}"
    assert f"{fixture_site}/" in stored, "the home page was not stored"

    # Discovered only by following a link, never advertised in the sitemap.
    assert f"{fixture_site}/content/notes/20240102-Link-Only-Note.html" in stored

    # The flaky page dropped two connections and still ended up in the knowledge base.
    assert FixtureHandler.flaky_hits >= 3
    assert result["retried_ok"] >= 1 or result["failed"] == 0

    # A 404 in the sitemap is recorded as gone, not as a failure.
    assert result["gone"] == 1

    # The linked PDF was collected.
    assert int(db.scalar("SELECT COUNT(*) FROM pages WHERE doc_type = 'pdf'")) == 1

    coverage = coverage_report(root=fixture_site)
    assert coverage["not_stored_count"] == 0, coverage["not_stored"]
    assert coverage["frontier_states"].get("queued", 0) == 0


def test_metadata_quality_after_a_crawl(fixture_site, temp_database):
    from crawler.crawler import SiteCrawler

    SiteCrawler(root=fixture_site, max_pages=100).crawl(mode="full")

    publication = db.query_one(
        "SELECT * FROM pages WHERE url LIKE ?", (f"%20230601-Biological-Weapons-Convention.html",)
    )
    assert publication["content_type"] == "Publication"
    assert publication["slug_date"] == "2023-06-01"
    assert publication["published_at"].startswith("2023-06-01")
    assert "Shambhavi Naik" in db.loads(publication["authors"], [])
    assert publication["word_count"] > 40
    assert publication["body_quality"] == "ok"

    blog = db.query_one("SELECT * FROM pages WHERE url LIKE ?", ("%Nexperia%",))
    assert blog["content_type"] == "Blog"
    assert "Semiconductors" in db.loads(blog["themes"], [])
    assert db.loads(blog["videos"], []), "the embedded video should be captured"

    # Navigation-only pages are stored as records but withheld from retrieval.
    assert db.query_one("SELECT url FROM pages WHERE url LIKE ?", ("%/menu",)) is not None
    assert db.query_one("SELECT uuid FROM documents WHERE url LIKE ?", ("%/menu",)) is None

    documents = int(db.scalar("SELECT COUNT(*) FROM documents WHERE source_type = 'website'"))
    assert documents >= 5


def test_incremental_recrawl_detects_no_change(fixture_site, temp_database):
    from crawler.crawler import SiteCrawler

    SiteCrawler(root=fixture_site, max_pages=100).crawl(mode="full")
    second = SiteCrawler(root=fixture_site, max_pages=100).crawl(mode="full")

    assert second["new"] == 0
    assert second["unchanged"] >= 5
    assert second["changed"] == 0


def test_interrupted_crawl_resumes_from_the_frontier(fixture_site, temp_database):
    from crawler.crawler import SiteCrawler, resume_crawl

    first = SiteCrawler(root=fixture_site, max_pages=3).crawl(mode="full")
    assert first["seen"] == 3
    assert first["queued_remaining"] > 0

    second = resume_crawl(max_pages=100, root=fixture_site)
    assert second["seen"] >= 1
    assert second["queued_remaining"] == 0
    assert int(db.scalar("SELECT COUNT(*) FROM pages WHERE doc_type = 'html'")) >= 6


def test_the_crawler_stays_on_the_site_it_was_asked_to_crawl(fixture_site, temp_database):
    """The failure this guards against turned a site crawl into a web crawl.

    A blog post citing a World Bank report used to drag in that host, its robots.txt, its
    certificates and its timeouts — and hundreds of third-party PDFs ended up in the
    knowledge base as though they were the institution's own research.
    """
    from crawler.crawler import SiteCrawler, coverage_report

    result = SiteCrawler(root=fixture_site, max_pages=100).crawl(mode="full")

    assert FixtureHandler.external_hits == 0, "the crawler fetched a URL on another host"
    assert FixtureHandler.hosts_seen and all(
        host.startswith("127.0.0.1") for host in FixtureHandler.hosts_seen
    ), f"requests went to other hosts: {FixtureHandler.hosts_seen}"

    stored_hosts = {row["url"].split("/")[2] for row in db.query("SELECT url FROM pages")}
    assert stored_hosts == {fixture_site.split("//")[1]}
    assert result["off_site_blocked"] == 0
    assert result["external_pdfs_skipped"] >= 1, "the cited external PDF should have been skipped"
    assert coverage_report(root=fixture_site)["off_site_pages_stored"] == 0


def test_external_citations_are_recorded_without_being_fetched(fixture_site, temp_database):
    from crawler.crawler import SiteCrawler

    SiteCrawler(root=fixture_site, max_pages=100).crawl(mode="full")

    document = db.query_one("SELECT metadata FROM documents WHERE url LIKE ?", ("%Nexperia%",))
    metadata = db.loads(document["metadata"], {})
    cited = metadata.get("cited_external_pdfs", [])
    assert any("worldbank-report.pdf" in url for url in cited), cited
    assert db.query_one("SELECT url FROM pages WHERE url LIKE ?", ("%worldbank-report%",)) is None


def test_prune_external_cleans_a_database_polluted_by_an_earlier_crawl(fixture_site, temp_database):
    from crawler.crawler import SiteCrawler, prune_external

    SiteCrawler(root=fixture_site, max_pages=100).crawl(mode="full")
    clean_pages = int(db.scalar("SELECT COUNT(*) FROM pages"))

    # Simulate what the old crawler left behind.
    db.upsert("pages", {"url": "https://www.rand.org/pubs/RR1708.pdf", "doc_type": "pdf", "title": "RAND report"}, conflict_key="url")
    db.upsert(
        "documents",
        {"uuid": "pdf::https://www.rand.org/pubs/RR1708.pdf", "source_type": "pdf",
         "url": "https://www.rand.org/pubs/RR1708.pdf", "title": "RAND report", "body": "Third-party research."},
        conflict_key="uuid",
    )

    preview = prune_external(root=fixture_site, dry_run=True)
    assert preview["would_remove_pages"] == 1
    assert "rand.org" in preview["hosts"]
    assert int(db.scalar("SELECT COUNT(*) FROM pages")) == clean_pages + 1

    report = prune_external(root=fixture_site)
    assert report["removed_pages"] == 1
    assert report["removed_documents"] == 1
    assert int(db.scalar("SELECT COUNT(*) FROM pages")) == clean_pages
    assert db.query_one("SELECT uuid FROM documents WHERE url LIKE ?", ("%rand.org%",)) is None
