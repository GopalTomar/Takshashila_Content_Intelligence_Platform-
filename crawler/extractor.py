"""HTML metadata and content extraction.

The knowledge base is only as good as what comes out of a page, so this module works
harder than a bare text dump: it recovers dates from URL slugs when a page carries no
metadata, types each page from its path (publication, blog, podcast, book, course),
picks the densest content block when there is no <article> element, strips repeated site
chrome, and records how much usable text was actually found.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urldefrag, urljoin, urlparse

from utils.dates import to_iso
from utils.logging_utils import get_logger
from utils.text import (
    content_hash,
    dedupe_preserve_order,
    extract_organisations,
    extract_proper_nouns,
    keywords,
    normalise_whitespace,
    reading_time_minutes,
    summarise,
    weighted_themes,
    word_count,
)

log = get_logger(__name__)

BOILERPLATE_TAGS = ["script", "style", "noscript", "svg", "form", "iframe", "template"]
BOILERPLATE_SELECTORS = [
    "nav", "header", "footer", "aside", ".sidebar", ".menu", ".navbar", ".nav",
    ".cookie", ".newsletter-signup", ".subscribe", ".social", ".share", ".breadcrumb",
    ".site-header", ".site-footer", "#header", "#footer", "#menu", ".widget",
]
CONTENT_SELECTORS = [
    "article", "main", "[role=main]", ".entry-content", ".post-content", ".article-content",
    ".single-content", ".content-area", ".page-content", ".content", "#content", ".container",
]
TRACKING_PARAMS = re.compile(r"^(utm_|fbclid|gclid|mc_cid|mc_eid|igshid|ref$|source$)")

# Takshashila publishes at paths such as
#   /content/publications/20230601-Biological-Weapons-Convention.html
#   /content/blogs/20251114-The-Tussle-Over-Nexperia.html
SLUG_DATE_RE = re.compile(r"/(\d{4})(\d{2})(\d{2})[-_]")
LOOSE_DATE_RE = re.compile(r"/(\d{4})[-/](\d{2})[-/](\d{2})[-/]?")
BYLINE_RE = re.compile(r"^\s*(?:by|By|BY)[\s:]+([A-Z][\w.'\-]+(?:\s+[A-Z][\w.'\-]+){0,3}(?:\s*(?:,|and|&)\s*[A-Z][\w.'\-]+(?:\s+[A-Z][\w.'\-]+){0,3})*)")

CONTENT_TYPE_BY_PATH = [
    ("/content/publications", "Publication"),
    ("/content/blogs", "Blog"),
    ("/content/newsletters", "Newsletter"),
    ("/content/books", "Book"),
    ("/content/videos", "Video"),
    ("/publication", "Publication"),
    ("/research", "Publication"),
    ("/discussion-document", "Publication"),
    ("/issue-brief", "Publication"),
    ("/working-paper", "Publication"),
    ("/discussion-document", "Publication"),
    ("/policy-brief", "Publication"),
    ("/report", "Publication"),
    ("/pages/news", "OpEd"),
    ("/opeds", "OpEd"),
    ("/op-ed", "OpEd"),
    ("/oped", "OpEd"),
    ("/blog", "Blog"),
    ("/opinion", "Opinion"),
    ("/article", "Opinion"),
    ("/podcast", "Podcast"),
    ("/all-things-policy", "Podcast"),
    ("/newsletter", "Newsletter"),
    ("/book", "Book"),
    ("/course", "Course"),
    ("/programme", "Course"),
    ("/program", "Course"),
    ("/event", "Event"),
    ("/webinar", "Event"),
    ("/people", "Person"),
    ("/team", "Person"),
    ("/author", "Person"),
    ("/video", "Video"),
    ("/media", "Media mention"),
    ("/press", "Media mention"),
    ("/news", "News"),
    ("/about", "About"),
    ("/careers", "About"),
    ("/contact", "About"),
]

# Lines that appear on nearly every page of a site and add nothing to a chunk.
CHROME_LINES = re.compile(
    r"^(home|about|about us|contact|contact us|search|menu|close|read more|know more|learn more|"
    r"apply now|subscribe|newsletter|follow us|share|tweet|previous|next|back|all rights reserved|"
    r"privacy policy|terms|sitemap|copyright.*|©.*|takshashila institution)$",
    re.IGNORECASE,
)


@dataclass
class ExtractedPage:
    url: str
    canonical_url: Optional[str] = None
    title: Optional[str] = None
    meta_description: Optional[str] = None
    author: Optional[str] = None
    authors: List[str] = field(default_factory=list)
    published_at: Optional[str] = None
    modified_at: Optional[str] = None
    slug_date: Optional[str] = None
    content_type: Optional[str] = None
    category: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    breadcrumb: List[str] = field(default_factory=list)
    headings: List[Dict[str, str]] = field(default_factory=list)
    body: str = ""
    images: List[Dict[str, str]] = field(default_factory=list)
    pdf_links: List[str] = field(default_factory=list)           # PDFs on this site
    external_pdf_links: List[str] = field(default_factory=list)  # PDFs cited elsewhere
    videos: List[str] = field(default_factory=list)
    outbound_links: List[str] = field(default_factory=list)
    internal_links: List[str] = field(default_factory=list)
    entities: Dict[str, List[str]] = field(default_factory=dict)
    keywords: List[str] = field(default_factory=list)
    themes: List[str] = field(default_factory=list)
    programme: Optional[str] = None
    language: str = "en"
    word_count: int = 0
    reading_minutes: int = 0
    content_hash: str = ""
    summary: str = ""
    body_quality: str = "ok"  # ok | thin | empty


def normalise_url(url: str, base: Optional[str] = None) -> str:
    """Absolute, fragment-free, tracking-free URL with a stable trailing slash."""
    absolute = urljoin(base, url) if base else url
    absolute, _ = urldefrag(absolute)
    parsed = urlparse(absolute)
    query_parts = [part for part in parsed.query.split("&") if part and not TRACKING_PARAMS.match(part.split("=")[0])]
    query = "&".join(query_parts)
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc.lower()
    rebuilt = f"{scheme}://{netloc}{path}"
    return f"{rebuilt}?{query}" if query else rebuilt


def same_site(url: str, root: str) -> bool:
    host = urlparse(url).netloc.lower().replace("www.", "")
    root_host = urlparse(root).netloc.lower().replace("www.", "")
    return host == root_host


def date_from_url(url: str) -> Optional[str]:
    """Recover a publication date from the URL slug, where the site encodes one."""
    path = urlparse(url).path
    match = SLUG_DATE_RE.search(path) or LOOSE_DATE_RE.search(path)
    if not match:
        return None
    year, month, day = match.groups()
    try:
        if not (1990 <= int(year) <= 2100 and 1 <= int(month) <= 12 and 1 <= int(day) <= 31):
            return None
    except ValueError:
        return None
    return f"{year}-{month}-{day}"


def content_type_from_url(url: str) -> Optional[str]:
    path = urlparse(url).path.lower()
    for fragment, label in CONTENT_TYPE_BY_PATH:
        if fragment in path:
            return label
    if path in ("", "/"):
        return "Home"
    return None


def title_from_slug(url: str) -> Optional[str]:
    """Turn `20251114-The-Tussle-Over-Nexperia.html` into a readable title."""
    path = urlparse(url).path
    slug = path.rstrip("/").split("/")[-1]
    if not slug:
        return None
    slug = re.sub(r"\.(html?|php|aspx)$", "", slug, flags=re.IGNORECASE)
    slug = re.sub(r"^\d{8}[-_]", "", slug)
    slug = re.sub(r"^\d{4}[-_]\d{2}[-_]\d{2}[-_]", "", slug)
    words = [part for part in re.split(r"[-_]+", slug) if part]
    if not words:
        return None
    readable = " ".join(words)
    return readable if any(character.isalpha() for character in readable) else None


def programme_from_url(url: str) -> Optional[str]:
    """Infer a programme from the URL path — an observable fact, not a guess."""
    path = urlparse(url).path.lower()
    mapping = {
        "geospatial": "Geospatial Programme",
        "gcpp": "GCPP",
        "pgp": "PGP",
        "advanced-biology": "Advanced Biology Programme",
        "indo-pacific": "Indo-Pacific Studies",
        "high-tech": "High-Tech Geopolitics",
        "technology-policy": "Technology & Policy Programme",
        "strategic": "Strategic Studies",
        "economic": "Economic Policy",
    }
    for fragment, programme in mapping.items():
        if fragment in path:
            return programme
    return None


def _meta(soup, **attrs) -> Optional[str]:
    """Read a <meta> tag, e.g. _meta(soup, name="description") or _meta(soup, property="og:title")."""
    tag = soup.find("meta", attrs={key: value for key, value in attrs.items() if value})
    if tag and tag.get("content"):
        return normalise_whitespace(tag["content"])
    return None


def _json_ld(soup) -> List[Dict[str, Any]]:
    import json

    blocks: List[Dict[str, Any]] = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            payload = json.loads(tag.string or "{}")
        except (ValueError, TypeError):
            continue
        if isinstance(payload, list):
            blocks.extend([item for item in payload if isinstance(item, dict)])
        elif isinstance(payload, dict):
            if "@graph" in payload and isinstance(payload["@graph"], list):
                blocks.extend([item for item in payload["@graph"] if isinstance(item, dict)])
            else:
                blocks.append(payload)
    return blocks


def _authors_from_jsonld(block: Dict[str, Any]) -> List[str]:
    raw = block.get("author") or block.get("creator")
    names: List[str] = []
    if isinstance(raw, dict):
        if raw.get("name"):
            names.append(str(raw["name"]))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("name"):
                names.append(str(item["name"]))
            elif isinstance(item, str):
                names.append(item)
    elif isinstance(raw, str):
        names.append(raw)
    return [normalise_whitespace(name) for name in names if name]


# Words that mark a string as a role or a system account rather than a person's name.
NON_AUTHOR_TERMS = {
    "admin", "administrator", "editor", "staff", "team", "manager", "executive", "office",
    "coordinator", "assistant", "intern", "webmaster", "support", "info", "contact", "hr",
    "finance", "operations", "communications", "marketing", "faculty", "guest", "user",
    "unknown", "anonymous", "author", "wordpress", "system", "default", "takshashila",
    "institution", "programme", "program", "department", "the takshashila institution",
}


def _looks_like_person(name: str) -> bool:
    """A conservative test for whether a string is a person's name.

    The author dropdown was full of emails, job titles and 'Admin' because any meta or
    byline value was accepted. A name here is one to four capitalised words, no digits, no
    address markers, not a known role word.
    """
    name = normalise_whitespace(name or "")
    if not name or "@" in name or "<" in name or "http" in name.lower():
        return False
    if any(character.isdigit() for character in name):
        return False
    words = name.split()
    if not (1 <= len(words) <= 4):
        return False
    if name.lower() in NON_AUTHOR_TERMS:
        return False
    if all(word.lower() in NON_AUTHOR_TERMS for word in words):
        return False
    # Every word should read like a name: initial capital, mostly letters.
    for word in words:
        core = word.strip(".'-")
        if not core or not core[0].isupper() or sum(character.isalpha() for character in core) < len(core) - 1:
            return False
    return True


def _split_authors(value: Optional[str]) -> List[str]:
    if not value:
        return []
    value = re.sub(r"<[^>]+>", "", value)  # drop "<email@domain>"
    value = re.sub(r"\b(?:by|written by|posted by|author)\b[:\s]*", "", value, flags=re.IGNORECASE)
    parts = re.split(r"\s*(?:,|&|\band\b|;|/|\|)\s*", value)
    cleaned = [normalise_whitespace(part).strip('"\'') for part in parts]
    return [part for part in cleaned if _looks_like_person(part)][:6]


def _density_score(element) -> float:
    """Text length weighted by paragraph count — used when no content wrapper is marked up."""
    text = element.get_text(" ", strip=True)
    if not text:
        return 0.0
    paragraphs = len(element.find_all("p"))
    links = len(element.find_all("a"))
    link_penalty = 1.0 / (1.0 + links / max(1, paragraphs))
    return len(text) * (1 + paragraphs * 0.5) * link_penalty


def extract_page(html: str, url: str, programme_hint: Optional[str] = None) -> ExtractedPage:
    """Extract every metadata field the knowledge base stores from one HTML page."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "lxml") if _has_lxml() else BeautifulSoup(html or "", "html.parser")
    page = ExtractedPage(url=url)

    canonical = soup.find("link", rel=lambda value: value and "canonical" in value)
    page.canonical_url = (
        normalise_url(canonical["href"], url) if canonical and canonical.get("href") else normalise_url(url)
    )

    page.title = normalise_whitespace(soup.title.get_text()) if soup.title else None
    og_title = _meta(soup, property="og:title")
    if og_title and (not page.title or len(og_title) > len(page.title)):
        page.title = og_title
    heading_one = soup.find("h1")
    if heading_one and _text_of(heading_one) and (not page.title or len(page.title) < 6):
        page.title = _text_of(heading_one)
    if not page.title or len(page.title) < 6:
        page.title = title_from_slug(url) or page.title

    page.meta_description = _meta(soup, name="description") or _meta(soup, property="og:description")
    page.language = (soup.html.get("lang") if soup.html and soup.html.get("lang") else "en").split("-")[0]

    page.author = (
        _meta(soup, name="author")
        or _meta(soup, property="article:author")
        or _text_of(soup.select_one(".author, .byline, .post-author, [rel=author]"))
        or None
    )
    page.published_at = to_iso(
        _meta(soup, property="article:published_time")
        or _meta(soup, name="date")
        or _meta(soup, name="publish_date")
        or _attr_of(soup.select_one("time[datetime]"), "datetime")
    )
    page.modified_at = to_iso(_meta(soup, property="article:modified_time") or _meta(soup, name="last-modified"))

    for block in _json_ld(soup):
        names = _authors_from_jsonld(block)
        if names:
            page.authors.extend(names)
            page.author = page.author or names[0]
        if not page.published_at and block.get("datePublished"):
            page.published_at = to_iso(block["datePublished"])
        if not page.modified_at and block.get("dateModified"):
            page.modified_at = to_iso(block["dateModified"])
        if not page.category and block.get("articleSection"):
            page.category = str(block["articleSection"])

    # The URL carries a date on this site even where the markup does not.
    page.slug_date = date_from_url(url)
    if not page.published_at and page.slug_date:
        page.published_at = page.slug_date

    page.content_type = content_type_from_url(url)
    page.tags = dedupe_preserve_order(
        [_text_of(tag) for tag in soup.select("a[rel=tag], .tags a, .post-tags a, .tag, .categories a")]
        + [part.strip() for part in (_meta(soup, name="keywords") or "").split(",") if part.strip()]
    )[:20]
    page.category = page.category or _text_of(soup.select_one(".category, .post-category, [rel=category]")) or None
    page.breadcrumb = [
        _text_of(item)
        for item in soup.select(".breadcrumb a, nav[aria-label=breadcrumb] a, .breadcrumbs a")
        if _text_of(item)
    ]

    # Media embeds must be collected before <iframe> is stripped as boilerplate.
    for frame in soup.find_all(["iframe", "video", "source", "embed", "audio"]):
        source = frame.get("src") or frame.get("data-src")
        if source and any(
            host in source for host in ("youtube", "youtu.be", "vimeo", "spotify", "soundcloud", "buzzsprout", ".mp4", ".mp3")
        ):
            page.videos.append(normalise_url(source, url))

    for tag in soup(BOILERPLATE_TAGS):
        tag.decompose()

    content_root = _choose_content_root(soup)

    page.headings = [
        {"level": tag.name, "text": _text_of(tag)}
        for tag in content_root.find_all(["h1", "h2", "h3", "h4"])
        if _text_of(tag)
    ]

    page.body = _extract_body(content_root)
    page.body_quality = "empty" if not page.body else ("thin" if word_count(page.body) < 60 else "ok")

    # A byline often survives only as the first line of the body.
    if not page.authors:
        first_lines = page.body.split("\n")[:4]
        for line in first_lines:
            match = BYLINE_RE.match(line)
            if match:
                page.authors = _split_authors(match.group(1))
                break
    if not page.authors and page.author:
        page.authors = _split_authors(page.author)
    page.authors = [name for name in dedupe_preserve_order(page.authors) if _looks_like_person(name)][:6]
    page.author = page.authors[0] if page.authors else None

    for image in content_root.find_all("img"):
        source = image.get("src") or image.get("data-src")
        if not source:
            continue
        caption = image.get("alt") or ""
        figure = image.find_parent("figure")
        if figure and figure.find("figcaption"):
            caption = _text_of(figure.find("figcaption")) or caption
        page.images.append({"src": normalise_url(source, url), "caption": normalise_whitespace(caption)})

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        absolute = normalise_url(href, url)
        is_pdf = absolute.lower().split("?")[0].endswith(".pdf")
        if same_site(absolute, url):
            if is_pdf:
                page.pdf_links.append(absolute)
            page.internal_links.append(absolute)
        else:
            # A PDF on another host is a citation, not our material. It is recorded so the
            # reference survives, and it is not queued for download.
            if is_pdf:
                page.external_pdf_links.append(absolute)
            page.outbound_links.append(absolute)

    page.pdf_links = dedupe_preserve_order(page.pdf_links)
    page.external_pdf_links = dedupe_preserve_order(page.external_pdf_links)
    page.internal_links = dedupe_preserve_order(page.internal_links)
    page.outbound_links = dedupe_preserve_order(page.outbound_links)
    page.videos = dedupe_preserve_order(page.videos)

    blob = f"{page.title or ''}\n{page.body}"
    page.keywords = keywords(blob, top_n=18)
    page.themes = weighted_themes(page.title or "", page.body)
    page.entities = {
        "organisations": extract_organisations(blob),
        "people_or_places": extract_proper_nouns(page.body, top_n=20),
    }
    page.programme = programme_from_url(url) or programme_hint
    page.word_count = word_count(page.body)
    page.reading_minutes = reading_time_minutes(page.body)
    page.content_hash = content_hash(page.body)
    page.summary = page.meta_description or summarise(page.body)
    return page


def _choose_content_root(soup):
    """Prefer a marked-up content wrapper; fall back to the densest block of text."""
    for selector in CONTENT_SELECTORS:
        try:
            candidate = soup.select_one(selector)
        except Exception:
            continue
        if candidate and len(candidate.get_text(strip=True)) > 400:
            return candidate

    body = soup.body or soup
    best, best_score = body, _density_score(body) * 0.5
    for element in body.find_all(["div", "section", "td"], recursive=True):
        score = _density_score(element)
        if score > best_score:
            best, best_score = element, score
    if best is body:
        for selector in BOILERPLATE_SELECTORS:
            try:
                for tag in body.select(selector):
                    tag.decompose()
            except Exception:
                continue
    return best


def _extract_body(content_root) -> str:
    parts: List[str] = []
    for element in content_root.find_all(["p", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "td", "dd", "figcaption"]):
        text = _text_of(element)
        if not text or len(text) < 2:
            continue
        if CHROME_LINES.match(text.strip()):
            continue
        parts.append(text)
    body = normalise_whitespace("\n\n".join(dedupe_preserve_order(parts)))
    if len(body) < 200:
        fallback_lines = [
            line.strip()
            for line in content_root.get_text("\n").split("\n")
            if line.strip() and not CHROME_LINES.match(line.strip())
        ]
        fallback = normalise_whitespace("\n".join(dedupe_preserve_order(fallback_lines)))
        if len(fallback) > len(body):
            body = fallback
    return body


def _text_of(element) -> str:
    if element is None:
        return ""
    return normalise_whitespace(element.get_text(" "))


def _attr_of(element, attribute: str) -> Optional[str]:
    if element is None:
        return None
    return element.get(attribute)


def _has_lxml() -> bool:
    try:
        import lxml  # noqa: F401

        return True
    except ImportError:
        return False
