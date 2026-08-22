"""The connector contract and the normalised item every connector emits.

A connector's only job is discovery: turn a source into a list of SourceItem. It does not
store, embed or classify — those steps belong to the shared pipeline, so every source is
treated identically once it has produced items. Reliability behaviour (retries, timeouts,
graceful failure, logging) lives here in the base class, so a new connector inherits it
without re-implementing it, and a failure in one connector cannot stop the others.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from utils.logging_utils import get_logger

log = get_logger(__name__)

# Trust tiers, from most to least authoritative. These feed the correlation engine's
# policy-fit source-quality component, so a government portal outranks an aggregator.
# "flagship" sits just below primary/official records: it marks premium global and
# national mastheads (NYT, Reuters, AP, BBC, The Hindu, FT) and top-tier research
# institutions, so Pranay's request to weight the most reliable sources more strongly
# is honoured in ranking without conflating them with official/government records.
TRUST_TIERS = ("primary", "flagship", "established", "research", "aggregator", "other")


@dataclass
class SourceItem:
    """One discovered item, normalised into the platform's common schema.

    This is the single shape the pipeline consumes. It maps directly onto the fields that
    `news.ingest.store_article` already writes, so no connector needs to know how storage
    works.
    """

    title: str
    url: str
    summary: str = ""
    body: str = ""
    author: Optional[str] = None
    published: Optional[str] = None
    source: Optional[str] = None          # human label, e.g. "The Diplomat"
    source_type: str = "news"             # news | think_tank | research | government | code_release | dataset | rss
    trust_tier: str = "other"
    language: str = "en"
    tags: List[str] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_item(self) -> Dict[str, Any]:
        """The dict shape the existing pipeline's store_article expects, plus new fields."""
        return {
            "title": self.title,
            "link": self.url,
            "summary": self.summary or self.body[:600],
            "body": self.body or self.summary,
            "author": self.author,
            "published": self.published or "",
            "source": self.source,
            "source_type": self.source_type,
            "trust_tier": self.trust_tier,
            "language": self.language,
            "tags": self.tags,
        }


@dataclass
class SourceSpec:
    """Declarative configuration for one source. No code changes needed to add a source."""

    name: str                              # stable id, e.g. "the-diplomat"
    type: str                              # connector type key, e.g. "rss", "arxiv", "github_releases", "rest", "newsapi"
    label: str = ""                        # human label; defaults to name
    url: Optional[str] = None
    enabled: bool = True
    source_type: str = "news"
    trust_tier: str = "other"
    max_items: int = 40
    options: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.label:
            self.label = self.name.replace("-", " ").title()


class Connector:
    """Base class. Subclasses implement `discover`; everything else is shared."""

    type: str = "base"

    def __init__(self, spec: SourceSpec, timeout: Optional[int] = None, max_retries: int = 3):
        self.spec = spec
        from config.settings import settings

        self.timeout = timeout or settings.crawl_timeout
        self.max_retries = max_retries

    # ---- the one method a connector must implement ----
    def discover(self) -> List[SourceItem]:  # pragma: no cover - abstract
        raise NotImplementedError

    # ---- shared reliability: run discovery safely, never raising ----
    def run(self) -> List[SourceItem]:
        """Discover items, logging timing and swallowing failures so ingestion continues."""
        if not self.spec.enabled:
            log.info("source %s is disabled; skipping", self.spec.name)
            return []
        started = time.time()
        try:
            items = self.discover() or []
        except Exception as exc:  # a broken source must never stop the others
            log.warning("source %s failed: %s", self.spec.name, exc)
            return []
        # Stamp source identity and trust tier from the spec where the connector left them blank.
        for item in items:
            item.source = item.source or self.spec.label
            if not item.source_type or item.source_type == "news":
                item.source_type = self.spec.source_type
            if item.trust_tier == "other":
                item.trust_tier = self.spec.trust_tier
        items = items[: self.spec.max_items]
        log.info("source %s discovered %s item(s) in %.2fs", self.spec.name, len(items), time.time() - started)
        return items

    # ---- shared HTTP with retries, timeout and a browser fallback ----
    def http_get(self, url: str, headers: Optional[Dict[str, str]] = None, params: Optional[Dict[str, Any]] = None):
        import requests

        from config.settings import settings

        browser_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
        agents = [settings.crawl_user_agent, browser_ua]
        last_error: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            user_agent = agents[min(attempt - 1, len(agents) - 1)]
            try:
                response = requests.get(
                    url,
                    headers={"User-Agent": user_agent, **(headers or {})},
                    params=params,
                    timeout=self.timeout,
                )
                response.raise_for_status()
                return response
            except Exception as exc:
                last_error = exc
                if attempt < self.max_retries:
                    time.sleep(min(8.0, 1.5 * attempt))
        raise RuntimeError(f"GET {url} failed after {self.max_retries} attempt(s): {last_error}")


# Connector types register themselves here so the registry can build them from config.
_CONNECTOR_TYPES: Dict[str, Callable[..., Connector]] = {}


def register_connector(type_key: str):
    def decorator(cls):
        cls.type = type_key
        _CONNECTOR_TYPES[type_key] = cls
        return cls

    return decorator


def connector_types() -> Dict[str, Callable[..., Connector]]:
    return dict(_CONNECTOR_TYPES)
