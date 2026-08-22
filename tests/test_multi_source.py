"""Multi-source ingestion: connectors, normalisation, and the unified pipeline.

A fixture server on localhost serves an RSS feed, an arXiv-style Atom response, a GitHub
releases JSON payload and a generic REST payload. The test proves that every source type
flows through the same store_article pipeline, that one failing source does not stop the
others, and that the legacy feeds= path is unchanged.
"""
from __future__ import annotations

import http.server
import socketserver
import threading

import pytest

from database import db
from news.sources.base import SourceItem, SourceSpec

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Think tank on chip policy</title><link>{base}/a1</link>
<description>Analysis of semiconductor supply chains.</description><pubDate>Fri, 25 Jul 2026 10:00:00 GMT</pubDate></item>
<item><title>Space policy update</title><link>{base}/a2</link>
<description>ISRO and the space economy.</description><pubDate>Fri, 25 Jul 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""

ARXIV = """<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Deep learning for remote sensing</title>
<summary>A survey of geospatial computer vision methods.</summary>
<published>2026-07-24T00:00:00Z</published>
<id>{base}/abs/2607.00001</id>
<author><name>A Researcher</name></author></entry>
</feed>"""

RELEASES = """[
  {"name": "v1.2.0", "tag_name": "v1.2.0", "html_url": "__BASE__/repo/releases/v1.2.0",
   "body": "Adds raster support.", "published_at": "2026-07-20T00:00:00Z", "author": {"login": "dev"}}
]"""

REST = """{"data": {"articles": [
  {"headline": "Government portal notice on data policy", "link": "__BASE__/gov/1",
   "abstract": "New geospatial data guidelines.", "date": "2026-07-22"}
]}}"""


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, body: bytes, content_type: str):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        base = f"http://{self.headers.get('Host')}"
        path = self.path.split("?")[0]
        if path == "/rss":
            return self._send(RSS.format(base=base).encode(), "application/rss+xml")
        if path == "/arxiv":
            return self._send(ARXIV.format(base=base).encode(), "application/atom+xml")
        if path == "/releases":
            return self._send(RELEASES.replace("__BASE__", base).encode(), "application/json")
        if path == "/rest":
            return self._send(REST.replace("__BASE__", base).encode(), "application/json")
        if path == "/broken":
            self.send_response(500)
            self.end_headers()
            return
        return self._send(b"<html><body><p>ok</p></body></html>", "text/html")

    def log_message(self, *args):
        return


@pytest.fixture()
def server():
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host, port = srv.server_address
    yield f"http://{host}:{port}"
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "ms.sqlite3")
    db.close_connection()
    db.init_db(tmp_path / "ms.sqlite3")
    yield
    db.close_connection()


def _spec(name, type_, base, path, **kw):
    return SourceSpec(name=name, type=type_, url=f"{base}{path}" if path else None, **kw)


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    # The graceful-failure test deliberately hits unreachable hosts; keep retries cheap.
    from news.sources import base as base_module

    original_init = base_module.Connector.__init__

    def patched(self, spec, timeout=None, max_retries=3):
        original_init(self, spec, timeout=5, max_retries=1)

    monkeypatch.setattr(base_module.Connector, "__init__", patched)


def test_url_based_connectors_produce_normalised_items(server, temp_db):
    """RSS and REST connectors point at the fixture; both normalise to SourceItem."""
    from news.sources import build_connectors

    specs = [
        _spec("t-rss", "rss", server, "/rss", source_type="think_tank", trust_tier="research"),
        _spec("t-rest", "rest", server, None,
              options={"endpoint": f"{server}/rest", "items_path": "data.articles",
                       "fields": {"title": "headline", "url": "link", "summary": "abstract", "published": "date"}},
              source_type="government", trust_tier="primary"),
    ]
    all_items = []
    for connector in build_connectors(specs):
        all_items.extend(connector.run())

    by_type = {}
    for item in all_items:
        by_type[item.source_type] = by_type.get(item.source_type, 0) + 1
    assert by_type.get("think_tank", 0) >= 2, f"RSS think-tank items missing: {by_type}"
    assert by_type.get("government", 0) >= 1, f"REST government item missing: {by_type}"
    for item in all_items:
        assert isinstance(item, SourceItem)
        assert item.title and item.url
        assert item.trust_tier in ("primary", "established", "research", "aggregator", "other")


def test_arxiv_and_github_parsers_normalise_offline(server, temp_db):
    """arXiv and GitHub connectors build their own remote URLs, so their parsing is checked
    directly against fixture payloads rather than over the network."""
    from news.sources.connectors import ArxivConnector, GitHubReleasesConnector

    arxiv = ArxivConnector(_spec("t-arxiv", "arxiv", server, None, options={"query": "geospatial"}))
    arxiv.http_get = lambda url, **kw: type("R", (), {"text": ARXIV.format(base=server)})()
    items = arxiv.discover()
    assert items and items[0].source_type == "research" and items[0].author == "A Researcher"

    gh = GitHubReleasesConnector(_spec("t-gh", "github_releases", server, None, options={"repo": "x/y"}))
    gh.http_get = lambda url, **kw: type("R", (), {"json": lambda self=None: __import__("json").loads(RELEASES.replace("__BASE__", server))})()
    releases = gh.discover()
    assert releases and releases[0].source_type == "code_release" and releases[0].trust_tier == "primary"


def test_a_failing_connector_does_not_stop_the_others(server, temp_db):
    from news.sources import build_connectors

    specs = [
        _spec("broken", "rest", server, None, options={"endpoint": f"{server}/broken"}),
        _spec("good", "rss", server, "/rss", source_type="news", trust_tier="established"),
    ]
    items = []
    for connector in build_connectors(specs):
        items.extend(connector.run())  # broken one returns [] rather than raising
    assert len(items) >= 2  # the good RSS source still delivered


def test_items_flow_through_the_same_store_pipeline(server, temp_db):
    from news.ingest import store_article
    from news.sources.connectors import RSSConnector

    spec = _spec("t-rss", "rss", server, "/rss", source_type="think_tank", trust_tier="research")
    items = RSSConnector(spec).run()
    stored = sum(1 for item in items if store_article(item.to_item(), source=item.source))
    assert stored >= 2

    row = db.query_one("SELECT source_type, trust_tier, themes FROM news_articles LIMIT 1")
    assert row["source_type"] == "think_tank"
    assert row["trust_tier"] == "research"
    # Themes were detected by the shared pipeline, not the connector.
    assert row["themes"] is not None


def test_legacy_feeds_argument_still_works(server, temp_db):
    from news.ingest import refresh_news

    result = refresh_news(feeds=[f"{server}/rss"], include_newsapi=False)
    assert result["added"] >= 2
    assert "per_source" not in result  # legacy path returns the original shape


def test_registry_loads_default_catalogue():
    from news.sources import load_source_specs

    specs = load_source_specs()
    assert len(specs) >= 10
    names = {spec.name for spec in specs}
    assert "the-diplomat" in names
    assert "arxiv-cs-cv" in names
    assert "github-geospatial-oss" in names
    types = {spec.type for spec in specs}
    assert {"rss", "arxiv", "github_releases"} <= types


# ------------------------------------------------------------ gap analysis --
def test_gap_analysis_ranks_by_mission_weighted_scarcity(temp_db):
    """A theme with external interest, no internal research and high mission priority ranks
    above a peripheral theme with the same counts."""
    import hashlib

    from news.gap_analysis import analyse_gaps

    def seed(theme, n, tier="established"):
        for i in range(n):
            aid = hashlib.sha1(f"{theme}-{i}".encode()).hexdigest()[:16]
            db.upsert("news_articles", {
                "id": aid, "url": f"https://example.com/{theme}-{i}", "headline": f"{theme} development {i}",
                "summary": theme, "body": theme, "source": "example.com", "source_type": "news",
                "trust_tier": tier, "published_at": "2026-07-25T10:00:00+05:30",
                "themes": db.dumps([theme]), "content_hash": aid,
            }, conflict_key="id")

    # Semiconductors is central to the mission (0.95); Urban is peripheral (0.35).
    seed("Semiconductors", 4)
    seed("Urban & Infrastructure", 4)

    gaps = {g.theme: g for g in analyse_gaps(min_external=2)}
    assert "Semiconductors" in gaps and "Urban & Infrastructure" in gaps
    # Same external counts, same (zero) internal — mission priority breaks the tie.
    assert gaps["Semiconductors"].gap_score > gaps["Urban & Infrastructure"].gap_score
    assert gaps["Semiconductors"].mission_priority > gaps["Urban & Infrastructure"].mission_priority


def test_priority_gap_band_requires_mission_relevance(temp_db):
    import hashlib

    from news.gap_analysis import analyse_gaps

    for i in range(4):
        aid = hashlib.sha1(f"ai-{i}".encode()).hexdigest()[:16]
        db.upsert("news_articles", {
            "id": aid, "url": f"https://thehindu.com/ai-{i}", "headline": f"AI governance {i}",
            "summary": "ai", "body": "ai", "source": "thehindu.com", "source_type": "news",
            "trust_tier": "established", "published_at": "2026-07-25T10:00:00+05:30",
            "themes": db.dumps(["Artificial Intelligence"]), "content_hash": aid,
        }, conflict_key="id")

    gaps = {g.theme: g for g in analyse_gaps(min_external=2)}
    ai = gaps["Artificial Intelligence"]
    # Central theme (0.95), active externally, no internal docs in this fresh DB → priority gap.
    assert ai.band == "Priority gap"
    assert "no research" in ai.rationale.lower() or "candidate for new work" in ai.rationale.lower()


def test_store_article_persists_source_metadata(temp_db):
    from news.ingest import store_article

    item = {
        "title": "Research paper on geospatial ML", "link": "https://arxiv.org/abs/1",
        "summary": "A study.", "body": "A study of remote sensing.",
        "source": "arXiv cs.CV", "source_type": "research", "trust_tier": "research",
        "author": "A Researcher", "tags": ["cs.CV"],
    }
    assert store_article(item)
    row = db.query_one("SELECT source_type, trust_tier, author FROM news_articles WHERE url = 'https://arxiv.org/abs/1'")
    assert row["source_type"] == "research"
    assert row["trust_tier"] == "research"
    assert row["author"] == "A Researcher"
