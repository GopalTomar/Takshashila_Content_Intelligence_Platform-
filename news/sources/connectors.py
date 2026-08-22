"""Concrete connectors, one per source type.

Each reuses the platform's existing helpers wherever they exist (the RSS parser, the
NewsAPI fetcher) rather than duplicating logic. A new source type is a new class with a
`discover` method and a `@register_connector` decorator — nothing else in the pipeline
changes.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from news.sources.base import Connector, SourceItem, register_connector
from utils.logging_utils import get_logger
from utils.text import clean_html, normalise_whitespace

log = get_logger(__name__)


@register_connector("rss")
class RSSConnector(Connector):
    """RSS and Atom feeds. Delegates parsing to the existing news.ingest helpers so the
    behaviour is identical to the platform's original RSS path."""

    def discover(self) -> List[SourceItem]:
        from news.ingest import fetch_feed

        items = fetch_feed(self.spec.url, limit=self.spec.max_items)
        return [
            SourceItem(
                title=entry.get("title", ""),
                url=entry.get("link", ""),
                summary=entry.get("summary", ""),
                published=entry.get("published", ""),
                source=self.spec.label,
                source_type=self.spec.source_type,
                trust_tier=self.spec.trust_tier,
            )
            for entry in items
            if entry.get("title") and entry.get("link")
        ]


@register_connector("arxiv")
class ArxivConnector(Connector):
    """arXiv Atom API. Configured by category (e.g. cs.CV) or a search query."""

    ENTRY_RE = re.compile(r"<entry>(.*?)</entry>", re.DOTALL)
    FIELD = {
        "title": re.compile(r"<title>(.*?)</title>", re.DOTALL),
        "summary": re.compile(r"<summary>(.*?)</summary>", re.DOTALL),
        "published": re.compile(r"<published>(.*?)</published>", re.DOTALL),
        "id": re.compile(r"<id>(.*?)</id>", re.DOTALL),
    }
    AUTHOR_RE = re.compile(r"<author>\s*<name>(.*?)</name>", re.DOTALL)

    def discover(self) -> List[SourceItem]:
        category = self.spec.options.get("category")
        query = self.spec.options.get("query")
        search = f"cat:{category}" if category else (query or "cat:cs.CV")
        url = (
            "http://export.arxiv.org/api/query"
            f"?search_query={search}&sortBy=submittedDate&sortOrder=descending"
            f"&max_results={self.spec.max_items}"
        )
        response = self.http_get(url)
        items: List[SourceItem] = []
        for block in self.ENTRY_RE.findall(response.text):
            title = normalise_whitespace(self._first(self.FIELD["title"], block))
            summary = normalise_whitespace(self._first(self.FIELD["summary"], block))
            link = (self._first(self.FIELD["id"], block) or "").strip()
            authors = [normalise_whitespace(name) for name in self.AUTHOR_RE.findall(block)]
            if not title or not link:
                continue
            items.append(
                SourceItem(
                    title=title,
                    url=link,
                    summary=summary,
                    body=summary,
                    author=", ".join(authors[:4]) if authors else None,
                    published=self._first(self.FIELD["published"], block),
                    source=self.spec.label,
                    source_type="research",
                    trust_tier="research",
                    tags=[category] if category else [],
                )
            )
        return items

    @staticmethod
    def _first(pattern, text: str) -> str:
        match = pattern.search(text)
        return match.group(1) if match else ""


@register_connector("github_releases")
class GitHubReleasesConnector(Connector):
    """Latest releases of a GitHub repository, via the public REST API.

    Reads GITHUB_TOKEN from settings when present (higher rate limit) but works without it.
    Repositories are given as "owner/name" in options.repos, or a single options.repo.
    """

    def discover(self) -> List[SourceItem]:
        from config.settings import settings

        repos: List[str] = self.spec.options.get("repos") or (
            [self.spec.options["repo"]] if self.spec.options.get("repo") else []
        )
        if not repos:
            log.warning("github_releases source %s has no repos configured", self.spec.name)
            return []
        headers = {"Accept": "application/vnd.github+json"}
        token = getattr(settings, "github_token", None)
        if token:
            headers["Authorization"] = f"Bearer {token}"

        per_repo = max(1, self.spec.max_items // max(1, len(repos)))
        items: List[SourceItem] = []
        for repo in repos:
            try:
                response = self.http_get(
                    f"https://api.github.com/repos/{repo}/releases",
                    headers=headers,
                    params={"per_page": per_repo},
                )
                releases = response.json()
            except Exception as exc:
                log.warning("github_releases: %s failed: %s", repo, exc)
                continue
            for release in releases if isinstance(releases, list) else []:
                name = release.get("name") or release.get("tag_name") or ""
                if not name or not release.get("html_url"):
                    continue
                body = normalise_whitespace(release.get("body") or "")[:2000]
                items.append(
                    SourceItem(
                        title=f"{repo}: {name}",
                        url=release["html_url"],
                        summary=body[:400] or f"Release {name} of {repo}.",
                        body=body,
                        author=(release.get("author") or {}).get("login"),
                        published=release.get("published_at") or release.get("created_at"),
                        source=self.spec.label,
                        source_type="code_release",
                        trust_tier="primary",
                        tags=[repo, "release"],
                    )
                )
        return items


@register_connector("rest")
class RestJSONConnector(Connector):
    """A generic REST/JSON source, mapped to items by a small field map in options.

    options:
      endpoint     : URL to GET
      items_path   : dotted path to the list of records (e.g. "data.articles"); "" means the top level is the list
      fields       : {title,url,summary,published,author} -> key in each record (dotted paths allowed)
      params/headers : passed through to the request
    This covers official REST APIs and news APIs that are not NewsAPI, without new code.
    """

    def discover(self) -> List[SourceItem]:
        options = self.spec.options
        endpoint = options.get("endpoint") or self.spec.url
        if not endpoint:
            log.warning("rest source %s has no endpoint", self.spec.name)
            return []
        response = self.http_get(endpoint, headers=options.get("headers"), params=options.get("params"))
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            log.warning("rest source %s returned non-JSON: %s", self.spec.name, exc)
            return []

        records = self._dig(payload, options.get("items_path", ""))
        if not isinstance(records, list):
            log.warning("rest source %s: items_path did not resolve to a list", self.spec.name)
            return []

        fields = options.get("fields", {})
        items: List[SourceItem] = []
        for record in records:
            title = normalise_whitespace(str(self._dig(record, fields.get("title", "title")) or ""))
            url = str(self._dig(record, fields.get("url", "url")) or "").strip()
            if not title or not url:
                continue
            summary = clean_html(str(self._dig(record, fields.get("summary", "summary")) or ""))
            items.append(
                SourceItem(
                    title=title,
                    url=url,
                    summary=summary,
                    body=summary,
                    author=self._opt(record, fields.get("author")),
                    published=self._opt(record, fields.get("published")),
                    source=self.spec.label,
                    source_type=self.spec.source_type,
                    trust_tier=self.spec.trust_tier,
                )
            )
        return items

    def _opt(self, record: Any, path):
        if not path:
            return None
        value = self._dig(record, path)
        return normalise_whitespace(str(value)) if value else None

    @staticmethod
    def _dig(payload: Any, path: str) -> Any:
        if not path:
            return payload
        current = payload
        for key in path.split("."):
            if isinstance(current, dict):
                current = current.get(key)
            else:
                return None
        return current


@register_connector("newsapi")
class NewsAPIConnector(Connector):
    """NewsAPI.org, when NEWS_API_KEY is set. Reuses the existing fetch_newsapi helper."""

    def discover(self) -> List[SourceItem]:
        from config.settings import settings
        from news.ingest import fetch_newsapi

        if not settings.news_api_key:
            return []
        query = self.spec.options.get("query", "India policy")
        entries = fetch_newsapi(query=query, page_size=self.spec.max_items)
        return [
            SourceItem(
                title=entry.get("title", ""),
                url=entry.get("link", ""),
                summary=entry.get("summary", ""),
                published=entry.get("published", ""),
                source=entry.get("source") or self.spec.label,
                source_type="news",
                trust_tier="established",
            )
            for entry in entries
            if entry.get("title") and entry.get("link")
        ]


@register_connector("html")
class HTMLScrapeConnector(Connector):
    """A listing page scraped for article links, using the platform's own extractor.

    options:
      list_url     : the index/listing page
      link_pattern : optional regex an <a href> must match to be treated as an article
      max_articles : how many links to follow (defaults to max_items)
    Each followed page is parsed by crawler.extractor.extract_page, so HTML scraping reuses
    the same extraction the website crawler uses — no second extraction path.
    """

    def discover(self) -> List[SourceItem]:
        from crawler.extractor import extract_page, normalise_url

        options = self.spec.options
        list_url = options.get("list_url") or self.spec.url
        if not list_url:
            return []
        response = self.http_get(list_url)
        pattern = re.compile(options["link_pattern"]) if options.get("link_pattern") else None

        hrefs: List[str] = []
        for match in re.finditer(r'href="([^"]+)"', response.text):
            href = normalise_url(match.group(1), list_url)
            if pattern and not pattern.search(href):
                continue
            if href not in hrefs and href != normalise_url(list_url):
                hrefs.append(href)
        max_articles = options.get("max_articles", self.spec.max_items)

        items: List[SourceItem] = []
        for href in hrefs[:max_articles]:
            try:
                page = extract_page(self.http_get(href).text, href)
            except Exception as exc:
                log.warning("html source %s: %s failed: %s", self.spec.name, href, exc)
                continue
            if not page.title or page.word_count < 40:
                continue
            items.append(
                SourceItem(
                    title=page.title,
                    url=page.url,
                    summary=page.summary,
                    body=page.body,
                    author=page.author,
                    published=page.published_at,
                    source=self.spec.label,
                    source_type=self.spec.source_type,
                    trust_tier=self.spec.trust_tier,
                    tags=page.themes,
                )
            )
        return items
