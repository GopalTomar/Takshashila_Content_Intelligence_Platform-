"""robots.txt handling. The crawler is polite by default and can be told to stop.

The file is fetched through the project's own fetcher rather than urllib, so it carries
the configured user agent, obeys the same timeouts, and survives the transient DNS and
reset failures that affect every other request.
"""
from __future__ import annotations

import urllib.robotparser as robotparser
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlparse

from config.settings import settings
from utils.logging_utils import get_logger

log = get_logger(__name__)


class RobotsPolicy:
    """Per-host robots.txt cache with crawl-delay and sitemap support."""

    def __init__(self, user_agent: Optional[str] = None, respect: Optional[bool] = None, fetcher=None):
        self.user_agent = user_agent or settings.crawl_user_agent
        self.respect = settings.crawl_respect_robots if respect is None else respect
        self._parsers: Dict[str, Optional[robotparser.RobotFileParser]] = {}
        self._fetcher = fetcher

    def _fetch_text(self, url: str) -> Optional[str]:
        try:
            if self._fetcher is None:
                from crawler.fetcher import Fetcher

                self._fetcher = Fetcher(delay=0.0, max_retries=2)
            result = self._fetcher.fetch(url)
            return result.text if result.ok else None
        except Exception as exc:  # pragma: no cover - network specific
            log.warning("Could not fetch %s: %s", url, exc)
            return None

    def _parser_for(self, url: str) -> Optional[robotparser.RobotFileParser]:
        parsed = urlparse(url)
        host = f"{parsed.scheme}://{parsed.netloc}"
        if host in self._parsers:
            return self._parsers[host]

        parser = robotparser.RobotFileParser()
        robots_url = urljoin(host, "/robots.txt")
        parser.set_url(robots_url)
        text = self._fetch_text(robots_url)
        if text is None:
            log.warning("No robots.txt available at %s; proceeding with the configured delay", robots_url)
            parser = None
        else:
            try:
                parser.parse(text.splitlines())
                log.info("robots.txt loaded for %s", host)
            except Exception as exc:
                log.warning("robots.txt at %s could not be parsed (%s); proceeding conservatively", robots_url, exc)
                parser = None
        self._parsers[host] = parser
        return parser

    def can_fetch(self, url: str) -> bool:
        if not self.respect:
            return True
        parser = self._parser_for(url)
        if parser is None:
            return True
        try:
            return parser.can_fetch(self.user_agent, url)
        except Exception:
            return True

    def crawl_delay(self, url: str, default: Optional[float] = None) -> float:
        fallback = settings.crawl_delay_seconds if default is None else default
        if not self.respect:
            return fallback
        parser = self._parser_for(url)
        if parser is None:
            return fallback
        try:
            delay = parser.crawl_delay(self.user_agent)
            # Honour a longer delay than ours, never a shorter one.
            return max(fallback, float(delay)) if delay else fallback
        except Exception:
            return fallback

    def sitemaps(self, url: str) -> List[str]:
        parser = self._parser_for(url)
        if parser is None:
            return []
        try:
            return list(parser.site_maps() or [])
        except Exception:
            return []
