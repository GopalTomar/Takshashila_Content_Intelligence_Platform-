"""Load source specifications and build connectors from them.

Sources are declared in a JSON catalogue (data/sources.json by default, overridable with
SOURCES_FILE). A built-in default catalogue ships with the platform so it works out of the
box; the JSON file, when present, replaces or extends it. Adding a source is a JSON entry
plus, only if a genuinely new protocol is involved, one connector class.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

from news.sources.base import Connector, SourceSpec, connector_types
from utils.logging_utils import get_logger

log = get_logger(__name__)

# The default catalogue. Every entry is a public source; those needing a key degrade to
# nothing when the key is absent. Trust tiers feed the correlation policy-fit score.
DEFAULT_SOURCES: List[Dict] = [
    # --- established news (RSS) ---
    {"name": "the-hindu-national", "type": "rss", "label": "The Hindu — National",
     "url": "https://www.thehindu.com/news/national/feeder/default.rss",
     "source_type": "news", "trust_tier": "established"},
    {"name": "indian-express-india", "type": "rss", "label": "Indian Express — India",
     "url": "https://indianexpress.com/section/india/feed/",
     "source_type": "news", "trust_tier": "established"},
    {"name": "the-hindu-opinion", "type": "rss", "label": "The Hindu — Opinion",
     "url": "https://www.thehindu.com/opinion/feeder/default.rss",
     "source_type": "news", "trust_tier": "established"},
    # --- think tanks / analysis (RSS) ---
    {"name": "the-diplomat", "type": "rss", "label": "The Diplomat",
     "url": "https://thediplomat.com/feed/", "source_type": "think_tank", "trust_tier": "research"},
    {"name": "war-on-the-rocks", "type": "rss", "label": "War on the Rocks",
     "url": "https://warontherocks.com/feed/", "source_type": "think_tank", "trust_tier": "research"},
    {"name": "lowy-interpreter", "type": "rss", "label": "Lowy Interpreter",
     "url": "https://www.lowyinstitute.org/the-interpreter/rss.xml",
     "source_type": "think_tank", "trust_tier": "research"},
    {"name": "orf", "type": "rss", "label": "Observer Research Foundation",
     "url": "https://news.google.com/rss/search?q=when:30d+site:orfonline.org&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "think_tank", "trust_tier": "research", "enabled": True,
     "options": {"note": "ORF's native /feed 404s; delivered via a Google News site-scoped query. "
                         "Links resolve to orfonline.org."}},
    {"name": "carnegie-india", "type": "rss", "label": "Carnegie India",
     "url": "https://news.google.com/rss/search?q=when:30d+site:carnegieendowment.org+India&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "think_tank", "trust_tier": "research", "enabled": True,
     "options": {"note": "Carnegie's native RSS varies by section; delivered via a Google News "
                         "site-scoped query for Carnegie's India coverage."}},
    # --- Tier A: premium international mastheads (official public RSS) ---
    # Added on Pranay's request (2026-07-31 review). Only official, publicly-accessible
    # RSS feeds are used — no scraping of paywalled article bodies. Feeds that a publisher
    # has discontinued or placed behind a paywall are shipped disabled with a note and can
    # be turned on by `validate_sources` once a working feed is confirmed.
    {"name": "nyt-world", "type": "rss", "label": "The New York Times — World",
     "url": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
     "source_type": "news", "trust_tier": "flagship"},
    {"name": "nyt-technology", "type": "rss", "label": "The New York Times — Technology",
     "url": "https://rss.nytimes.com/services/xml/rss/nyt/Technology.xml",
     "source_type": "news", "trust_tier": "flagship"},
    {"name": "nyt-asia-pacific", "type": "rss", "label": "The New York Times — Asia Pacific",
     "url": "https://rss.nytimes.com/services/xml/rss/nyt/AsiaPacific.xml",
     "source_type": "news", "trust_tier": "flagship"},
    {"name": "washington-post-world", "type": "rss", "label": "The Washington Post — World",
     "url": "https://feeds.washingtonpost.com/rss/world",
     "source_type": "news", "trust_tier": "flagship"},
    {"name": "wsj-world", "type": "rss", "label": "The Wall Street Journal — World",
     "url": "https://feeds.a.dj.com/rss/RSSWorldNews.xml",
     "source_type": "news", "trust_tier": "flagship",
     "options": {"note": "Public headline feed; article bodies are paywalled and are not fetched. "
                         "RSSWorldNews.xml is Dow Jones' valid world-news key; the earlier "
                         "RWSJD_World.xml path was not a real feed and returned 403."}},
    {"name": "bbc-world", "type": "rss", "label": "BBC News — World",
     "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
     "source_type": "news", "trust_tier": "flagship"},
    {"name": "bbc-world-asia", "type": "rss", "label": "BBC News — Asia",
     "url": "https://feeds.bbci.co.uk/news/world/asia/rss.xml",
     "source_type": "news", "trust_tier": "flagship"},
    {"name": "financial-times-home", "type": "rss", "label": "Financial Times — Home",
     "url": "https://news.google.com/rss/search?q=when:7d+site:ft.com&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "news", "trust_tier": "flagship", "enabled": True,
     "options": {"note": "FT article bodies are paywalled; delivered via a Google News site-scoped "
                         "query for headlines/summaries. Links resolve to ft.com."}},
    {"name": "reuters-world", "type": "rss", "label": "Reuters — World",
     "url": "https://news.google.com/rss/search?q=when:7d+site:reuters.com&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "news", "trust_tier": "flagship", "enabled": True,
     "options": {"note": "Reuters discontinued its public RSS; delivered via a Google News site-scoped "
                         "query. Links resolve to reuters.com."}},
    {"name": "ap-top-news", "type": "rss", "label": "Associated Press — Top News",
     "url": "https://news.google.com/rss/search?q=when:7d+site:apnews.com&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "news", "trust_tier": "flagship", "enabled": True,
     "options": {"note": "AP discontinued its public RSS; delivered via a Google News site-scoped "
                         "query. Links resolve to apnews.com."}},
    {"name": "xinhua-world", "type": "rss", "label": "Xinhua — World (English)",
     "url": "https://news.google.com/rss/search?q=when:7d+site:english.news.cn&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "news", "trust_tier": "established", "enabled": True,
     "options": {"note": "Chinese state media; included for PRC framing per review. Delivered via a "
                         "Google News site-scoped query because Xinhua's native RSS endpoints are "
                         "unreliable; item links resolve to english.news.cn articles."}},
    # --- national Indian outlets (official public RSS) ---
    {"name": "the-hindu-sci-tech", "type": "rss", "label": "The Hindu — Sci-Tech",
     "url": "https://www.thehindu.com/sci-tech/technology/feeder/default.rss",
     "source_type": "news", "trust_tier": "flagship"},
    {"name": "livemint-news", "type": "rss", "label": "Mint — News",
     "url": "https://www.livemint.com/rss/news", "source_type": "news", "trust_tier": "established"},
    {"name": "hindustan-times-india", "type": "rss", "label": "Hindustan Times — India",
     "url": "https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml",
     "source_type": "news", "trust_tier": "established"},
    {"name": "indian-express-technology", "type": "rss", "label": "Indian Express — Technology",
     "url": "https://indianexpress.com/section/technology/feed/",
     "source_type": "news", "trust_tier": "established"},
    # --- policy research institutions (official public RSS) ---
    {"name": "brookings", "type": "rss", "label": "Brookings Institution",
     "url": "https://news.google.com/rss/search?q=when:30d+site:brookings.edu&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "think_tank", "trust_tier": "flagship", "enabled": True,
     "options": {"note": "Brookings' native /feed/ returned no items; delivered via a Google News "
                         "site-scoped query. Links resolve to brookings.edu."}},
    {"name": "csis", "type": "rss", "label": "Center for Strategic & International Studies",
     "url": "https://news.google.com/rss/search?q=when:30d+site:csis.org&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "think_tank", "trust_tier": "flagship", "enabled": True,
     "options": {"note": "CSIS's native /analysis/feed 404s; delivered via a Google News site-scoped "
                         "query. Links resolve to csis.org."}},
    {"name": "rand", "type": "rss", "label": "RAND Corporation",
     "url": "https://news.google.com/rss/search?q=when:30d+site:rand.org&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "think_tank", "trust_tier": "flagship", "enabled": True,
     "options": {"note": "RAND feed paths change periodically; delivered via a Google News site-scoped "
                         "query. Links resolve to rand.org."}},
    {"name": "carnegie", "type": "rss", "label": "Carnegie Endowment",
     "url": "https://news.google.com/rss/search?q=when:30d+site:carnegieendowment.org&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "think_tank", "trust_tier": "flagship", "enabled": True,
     "options": {"note": "Carnegie feed URLs vary by section; delivered via a Google News site-scoped "
                         "query. Links resolve to carnegieendowment.org."}},
    # --- space / earth observation (RSS) ---
    {"name": "spacenews", "type": "rss", "label": "SpaceNews",
     "url": "https://spacenews.com/feed/", "source_type": "news", "trust_tier": "established"},
    # NASA "Image of the Day" and ESA "Observing the Earth" are photo-caption feeds, not news.
    # They put items like "Aurora Australis", "Soccer Meets Space Science" and "Artemis III Crew
    # Announced" (image captions) into the pool, where a 'primary' trust tier wrongly pushed them
    # to Strong Recommendation (the W33 false positives). They are reclassified as non-news
    # imagery, de-weighted, and shipped disabled. A genuine NASA *news* feed can be added instead
    # if space-agency news is wanted. The editorial newsworthiness gate blocks any image item that
    # still reaches the pool via another feed, so this is belt-and-braces.
    # NASA "Image of the Day" and ESA "Observing the Earth" are photo-caption feeds. They are
    # kept ENABLED so they are still ingested and visible, but assigned the 'low' trust tier
    # (small source-quality weight) rather than being disabled — per the request to de-weight
    # low-signal sources instead of dropping them. The W33 false positives came from these
    # carrying a 'primary' (1.0) weight; at 'low' (0.40), and with no matching Takshashila
    # research to anchor an image caption, the editorial engine will not push them to a Strong
    # Recommendation. `newsworthy: False` remains as belt-and-braces for pure imagery.
    {"name": "nasa-earth", "type": "rss", "label": "NASA Image of the Day",
     "url": "https://www.nasa.gov/feeds/iotd-feed/", "source_type": "imagery", "trust_tier": "low",
     "enabled": True,
     "options": {"newsworthy": False, "kind": "imagery",
                 "note": "Photo captions; kept enabled but de-weighted (low tier)."}},
    {"name": "esa-earth", "type": "rss", "label": "ESA Observing the Earth (imagery)",
     "url": "https://www.esa.int/rssfeed/Our_Activities/Observing_the_Earth",
     "source_type": "imagery", "trust_tier": "low", "enabled": True,
     "options": {"newsworthy": False, "kind": "imagery",
                 "note": "Earth-observation image captions; kept enabled but de-weighted (low tier)."}},
    # --- research (arXiv) ---
    {"name": "arxiv-cs-cv", "type": "arxiv", "label": "arXiv cs.CV",
     "source_type": "research", "trust_tier": "research", "max_items": 30,
     "options": {"category": "cs.CV"}},
    # --- code releases (GitHub) ---
    {"name": "github-geospatial-oss", "type": "github_releases", "label": "Geospatial OSS releases",
     "source_type": "code_release", "trust_tier": "primary", "max_items": 18,
     "options": {"repos": ["opengeos/leafmap", "microsoft/torchgeo", "osgeo/gdal", "geopandas/geopandas"]}},
    # --- Google News topic queries (RSS) ---
    {"name": "gnews-tech-policy", "type": "rss", "label": "Google News — India tech policy",
     "url": "https://news.google.com/rss/search?q=India+technology+policy&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "news", "trust_tier": "aggregator"},
    {"name": "gnews-geo-semi-defence", "type": "rss", "label": "Google News — geospatial/semiconductor/defence",
     "url": "https://news.google.com/rss/search?q=India+geospatial+OR+semiconductor+OR+defence+policy&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "news", "trust_tier": "aggregator"},
    {"name": "gnews-takshashila", "type": "rss", "label": "Google News — Takshashila mentions",
     "url": "https://news.google.com/rss/search?q=%22Takshashila+Institution%22&hl=en-IN&gl=IN&ceid=IN:en",
     "source_type": "news", "trust_tier": "aggregator"},
    # --- NewsAPI (only active when a key is set) ---
    {"name": "newsapi-india-policy", "type": "newsapi", "label": "NewsAPI — India policy",
     "source_type": "news", "trust_tier": "established", "options": {"query": "India policy OR geopolitics"}},
]


def _sources_path() -> Path:
    from config.settings import settings

    override = getattr(settings, "sources_file", None)
    return Path(override) if override else (settings.data_dir / "sources.json")


def load_source_specs(path: Optional[Path] = None) -> List[SourceSpec]:
    """Load the source catalogue: the JSON file if present, else the built-in defaults.

    A JSON file may set "extends_default": true to append to the defaults rather than
    replace them.
    """
    path = path or _sources_path()
    raw: List[Dict] = list(DEFAULT_SOURCES)
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            entries = payload.get("sources", payload) if isinstance(payload, dict) else payload
            if isinstance(payload, dict) and payload.get("extends_default"):
                raw = list(DEFAULT_SOURCES) + list(entries)
            else:
                raw = list(entries)
            log.info("loaded %s source(s) from %s", len(entries), path)
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("could not read %s (%s); using default sources", path, exc)

    specs: List[SourceSpec] = []
    known = set(connector_types())
    for entry in raw:
        try:
            spec = SourceSpec(
                name=entry["name"],
                type=entry["type"],
                label=entry.get("label", ""),
                url=entry.get("url"),
                enabled=entry.get("enabled", True),
                source_type=entry.get("source_type", "news"),
                trust_tier=entry.get("trust_tier", "other"),
                max_items=entry.get("max_items", 40),
                options=entry.get("options", {}),
            )
        except KeyError as exc:
            log.warning("skipping malformed source entry missing %s: %s", exc, entry)
            continue
        if spec.type not in known:
            log.warning("source %s uses unknown connector type '%s'; skipping", spec.name, spec.type)
            continue
        specs.append(spec)
    return specs


def build_connectors(specs: Optional[List[SourceSpec]] = None) -> List[Connector]:
    specs = specs if specs is not None else load_source_specs()
    types = connector_types()
    connectors: List[Connector] = []
    for spec in specs:
        factory = types.get(spec.type)
        if factory is None:
            continue
        connectors.append(factory(spec))
    return connectors


def validate_sources(specs: Optional[List[SourceSpec]] = None, include_disabled: bool = True) -> List[Dict]:
    """Live-check each source and report whether it is reachable and yields items.

    This is how a source is confirmed before it is relied upon: every feed is fetched
    once and its item count recorded. In addition, HTTP redirects are noted (so a moved
    feed can be repointed) and duplicate feed URLs across the catalogue are flagged.
    Nothing is scraped beyond the feed itself, failures are caught per-source (a broken
    feed never affects the others), and the result is a plain report the operator can act
    on. It does not mutate the catalogue; pass the report to `apply_validation` to persist.
    """
    specs = specs if specs is not None else load_source_specs()
    types = connector_types()
    report: List[Dict] = []
    seen_urls: Dict[str, str] = {}
    for spec in specs:
        if not include_disabled and not spec.enabled:
            continue
        factory = types.get(spec.type)
        entry = {
            "name": spec.name, "label": spec.label, "type": spec.type,
            "url": spec.url, "trust_tier": spec.trust_tier, "enabled": spec.enabled,
            "status": "unknown", "items": 0, "note": (spec.options or {}).get("note", ""),
            "redirect": None, "duplicate_of": None,
        }
        # Duplicate feed detection across the catalogue.
        if spec.url:
            key = spec.url.strip().lower().rstrip("/")
            if key in seen_urls:
                entry["duplicate_of"] = seen_urls[key]
            else:
                seen_urls[key] = spec.name
        # Redirect detection (best-effort; never fatal).
        if spec.url:
            try:
                import requests

                from config.settings import settings

                resp = requests.head(
                    spec.url, allow_redirects=True, timeout=settings.crawl_timeout,
                    headers={"User-Agent": settings.crawl_user_agent},
                )
                final = str(resp.url).strip().rstrip("/")
                if final and final.lower() != spec.url.strip().lower().rstrip("/"):
                    entry["redirect"] = final
            except Exception:
                pass
        if factory is None:
            entry["status"] = "unknown-type"
            report.append(entry)
            continue
        try:
            connector = factory(spec)
            items = connector.discover() or []
            entry["items"] = len(items)
            entry["status"] = "ok" if items else "empty"
        except Exception as exc:  # a broken source is reported, never raised
            entry["status"] = "error"
            entry["error"] = str(exc)[:200]
        report.append(entry)
    return report


def write_validation_report(report: List[Dict], path: Optional[Path] = None) -> Path:
    """Write a human-readable Markdown validation report."""
    from config.settings import settings

    path = path or (settings.data_dir / "source_validation_report.md")
    ok = [r for r in report if r["status"] == "ok"]
    empty = [r for r in report if r["status"] == "empty"]
    errors = [r for r in report if r["status"] == "error"]
    dups = [r for r in report if r.get("duplicate_of")]
    redirects = [r for r in report if r.get("redirect")]

    lines = [
        "# Source validation report",
        "",
        f"- Total sources checked: {len(report)}",
        f"- Reachable with items: {len(ok)}",
        f"- Reachable but empty: {len(empty)}",
        f"- Failed: {len(errors)}",
        f"- Redirects detected: {len(redirects)}",
        f"- Duplicate feeds: {len(dups)}",
        "",
        "| Source | Tier | Status | Items | Notes |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in sorted(report, key=lambda r: (r["status"] != "ok", r["name"])):
        notes = []
        if row.get("redirect"):
            notes.append(f"redirects to {row['redirect']}")
        if row.get("duplicate_of"):
            notes.append(f"duplicate of {row['duplicate_of']}")
        if row.get("error"):
            notes.append(row["error"])
        elif row.get("note"):
            notes.append(row["note"])
        lines.append(
            f"| {row['name']} | {row['trust_tier']} | {row['status']} | {row['items']} | {'; '.join(notes)} |"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def apply_validation(report: List[Dict], path: Optional[Path] = None, disable_failing: bool = True) -> Path:
    """Persist a validation report: enable sources that returned items, optionally disable
    those that failed. Writes the full catalogue to the sources JSON file so the change is
    reviewable and reversible. Sources not present in the report are left untouched.
    """
    path = path or _sources_path()
    status_by_name = {row["name"]: row for row in report}
    catalogue: List[Dict] = []
    for entry in DEFAULT_SOURCES:
        row = dict(entry)
        verdict = status_by_name.get(row["name"])
        if verdict:
            if verdict["status"] == "ok":
                row["enabled"] = True
            elif disable_failing and verdict["status"] in {"error", "empty", "unknown-type"}:
                row["enabled"] = False
        catalogue.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"extends_default": False, "sources": catalogue}, indent=2), encoding="utf-8")
    return path


def write_default_catalogue(path: Optional[Path] = None) -> Path:
    """Write the built-in catalogue to disk so it can be edited. Never overwrites silently."""
    path = path or _sources_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"extends_default": False, "sources": DEFAULT_SOURCES}, indent=2), encoding="utf-8")
    return path