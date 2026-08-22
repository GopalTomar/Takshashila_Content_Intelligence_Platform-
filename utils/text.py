"""Text cleaning, keyword extraction and lightweight entity detection.

Everything here is deterministic and rule-based: no model is required, and nothing
is invented. Where a signal is a heuristic, the calling code records it as such.
"""
from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from collections import Counter
from typing import Dict, Iterable, List, Sequence

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"[ \t\u00a0]+")
NEWLINE_RE = re.compile(r"\n{3,}")
URL_RE = re.compile(r"https?://[^\s<>\"')]+")
EMAIL_RE = re.compile(r"[\w.\-+]+@[\w\-]+\.[\w.\-]+")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\"'])")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z\-']{2,}")
PROPER_RE = re.compile(r"\b(?:[A-Z][a-z]{2,}|[A-Z]{2,})(?:\s+(?:of|and|for|the)?\s*[A-Z][a-z]{2,}|\s+[A-Z]{2,})*\b")
_TRIGGER_CACHE: Dict[str, re.Pattern] = {}
GMEET_BLOCK_RE = re.compile(r"-::~:~::[^\n]*?::~:~::-", re.DOTALL)

STOPWORDS = set(
    """a about above after again against all also am an and any are aren't as at be because been before being
    below between both but by can cannot could couldn't did didn't do does doesn't doing don't down during each few
    for from further had hadn't has hasn't have haven't having he her here hers herself him himself his how however i
    if in into is isn't it its itself just let's me more most mustn't my myself no nor not of off on once only or
    other ought our ours ourselves out over own same shan't she should shouldn't so some such than that the their
    theirs them themselves then there these they this those through to too under until up very was wasn't we were
    weren't what when where which while who whom why will with won't would wouldn't you your yours yourself
    yourselves will shall may might must one two three new use using used make made get got go going come said say
    says will also can may new like many much may per via within upon""".split()
)

# Takshashila research taxonomy. Each theme maps to trigger terms found in text.
TAXONOMY: Dict[str, List[str]] = {
    "Geospatial": ["geospatial", "gis", "remote sensing", "satellite imagery", "cartograph", "mapping", "isro", "nrsc", "survey of india", "geoai", "earth observation", "gnss", "navic"],
    "Space": ["space policy", "outer space", "isro", "launch vehicle", "satellite", "spacex", "in-space", "space station", "lunar", "chandrayaan", "gaganyaan"],
    "Semiconductors": ["semiconductor", "chip", "fab", "foundry", "wafer", "asml", "tsmc", "lithograph", "ism ", "silicon"],
    "Artificial Intelligence": ["artificial intelligence", " ai ", "machine learning", "llm", "large language model", "foundation model", "algorithm", "deepfake", "compute governance"],
    "Technology Policy": ["technology policy", "digital public infrastructure", "data protection", "dpdp", "platform regulation", "internet governance", "spectrum", "telecom"],
    "Cybersecurity": ["cyber", "ransomware", "malware", "encryption", "cert-in", "critical infrastructure", "information security"],
    "Defence & Military": ["defence", "military", "army", "navy", "air force", "drdo", "weapon", "missile", "war", "conflict", "theatre command", "deterrence"],
    "Nuclear": ["nuclear", "atomic energy", "npt", "uranium", "reactor", "smr", "iaea"],
    "China Studies": ["china", "chinese", "beijing", "pla ", "taiwan", "xi jinping", "cpc", "belt and road"],
    "Indo-Pacific": ["indo-pacific", "quad", "asean", "south china sea", "maritime security", "japan", "australia", "pacific"],
    "United States": ["united states", " us ", "washington", "white house", "pentagon", "congress of the united states"],
    "West Asia": ["west asia", "middle east", "israel", "iran", "gulf", "saudi", "uae", "palestin", "houthi"],
    "Neighbourhood": ["pakistan", "bangladesh", "sri lanka", "nepal", "myanmar", "afghanistan", "maldives", "bhutan"],
    "Economic Policy": ["economic", "economy", "fiscal", "gdp", "inflation", "trade", "tariff", "export", "import", "rbi", "budget", "manufacturing", "industrial policy"],
    "Health & Biosecurity": ["health", "pandemic", "biosecurity", "vaccine", "biotech", "epidemic", "hospital", "disease", "advanced biology", "genomic"],
    "Climate & Energy": ["climate", "emission", "renewable", "solar", "energy transition", "carbon", "coal", "water", "environment", "monsoon"],
    "Governance & Institutions": ["governance", "state capacity", "bureaucracy", "civil service", "judiciary", "justice", "police", "federalism", "election", "parliament", "regulation"],
    "Education & Skilling": ["education", "university", "skilling", "curriculum", "student", "school", "higher education", "research funding"],
    "Urban & Infrastructure": ["urban", "city", "municipal", "transport", "metro rail", "housing", "infrastructure", "bengaluru"],
    "Quantum": ["quantum computing", "quantum communication", "qubit", "quantum key", "post-quantum", "quantum technology"],
}

# Organisations worth detecting explicitly; keeps entity output stable and auditable.
KNOWN_ORGS = [
    "Takshashila Institution", "ISRO", "DRDO", "NITI Aayog", "RBI", "SEBI", "TRAI", "MeitY", "MEA",
    "Ministry of Defence", "Survey of India", "NRSC", "IN-SPACe", "UIDAI", "CERT-In", "WHO", "UN",
    "United Nations", "IMF", "World Bank", "WTO", "NATO", "ASEAN", "Quad", "BRICS", "G20", "IAEA",
    "TSMC", "NVIDIA", "OpenAI", "Google", "Microsoft", "Meta", "Amazon", "Reliance", "Tata",
]


def clean_html(raw: str | None) -> str:
    """Strip tags/entities from HTML fragments such as Google Calendar descriptions."""
    if not raw:
        return ""
    text = str(raw)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(p|div|li|tr|h[1-6])>", "\n", text, flags=re.I)
    text = re.sub(r"<li[^>]*>", "• ", text, flags=re.I)
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = GMEET_BLOCK_RE.sub(" ", text)
    text = re.sub(r"Join with Google Meet.*?(?=\n|$)", " ", text, flags=re.I | re.DOTALL)
    text = re.sub(r"More phone numbers:.*?(?=\n|$)", " ", text, flags=re.I)
    text = re.sub(r"Learn more about Meet at:.*?(?=\n|$)", " ", text, flags=re.I)
    text = re.sub(r"Please do not edit this section\.?", " ", text, flags=re.I)
    return normalise_whitespace(text)


# The signatures of UTF-8 bytes decoded as Latin-1 / CP1252. When a page's em-dash,
# curly quotes or bullet come through as these sequences, the text was mis-decoded upstream.
MOJIBAKE_MARKERS = ("\u00e2\u20ac", "\u00e2\u0080", "\u00c3\u00a9", "\u00c3\u00a8", "\u00c2\u00a0", "\u00e2\u0084")
_MOJIBAKE_MAP = {
    "\u00e2\u20ac\u201d": "\u2014", "\u00e2\u20ac\u201c": "\u2013",  # em / en dash
    "\u00e2\u20ac\u2122": "\u2019", "\u00e2\u20ac\u02dc": "\u2018",  # right / left single quote
    "\u00e2\u20ac\u0153": "\u201c", "\u00e2\u20ac\u009d": "\u201d",  # left / right double quote
    "\u00e2\u20ac\u00a6": "\u2026", "\u00e2\u20ac\u00a2": "\u2022",  # ellipsis, bullet
    "\u00e2\u20ac\u0090": "\u2010", "\u00c2\u00a0": " ", "\u00c2": "",
    "\u00e2\u201e\u00a2": "\u2122",
}


def fix_mojibake(text: str | None) -> str:
    """Repair text whose UTF-8 bytes were previously decoded as Latin-1 or CP1252.

    "State of AI Governance, 2024 \u00e2\u20ac\u201c Takshashila" becomes
    "State of AI Governance, 2024 \u2013 Takshashila". The reliable repair is to reverse the
    process — re-encode as Latin-1, decode as UTF-8 — and fall back to a targeted
    replacement table when that is not clean.
    """
    if not text or not any(marker in text for marker in MOJIBAKE_MARKERS):
        return text or ""
    try:
        repaired = text.encode("latin-1").decode("utf-8")
        if "\ufffd" not in repaired:
            return repaired
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    for broken, fixed in _MOJIBAKE_MAP.items():
        text = text.replace(broken, fixed)
    return text


STRAY_TAG_RE = re.compile(r"</?(?:div|span|p|br|a|ul|ol|li|strong|em|b|i|h[1-6]|table|tr|td|figure|figcaption|img|iframe)\b[^>]*>", re.IGNORECASE)
HTML_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);")


def sanitise_text(text: str | None) -> str:
    """Display-safe text: repair mojibake, strip stray HTML tags and decode entities.

    LinkedIn exports and some feeds leak fragments like "</div>" into titles and bodies.
    Because the dashboard HTML-escapes everything it renders, such fragments show up as
    literal "</div>" on screen. Cleaning them here fixes the display everywhere at once.
    """
    if not text:
        return ""
    text = fix_mojibake(str(text))
    text = STRAY_TAG_RE.sub(" ", text)
    text = re.sub(r"<[^>]{1,40}>", " ", text)  # any other short tag-like fragment
    try:
        import html as _html

        text = _html.unescape(text)
    except Exception:
        pass
    return normalise_whitespace(text)


def normalise_whitespace(text: str) -> str:
    text = fix_mojibake(text or "")
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = NEWLINE_RE.sub("\n\n", text)
    return text.strip()


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="ignore")).hexdigest()


def word_count(text: str) -> int:
    return len(WORD_RE.findall(text or ""))


def reading_time_minutes(text: str, wpm: int = 220) -> int:
    words = word_count(text)
    return max(1, round(words / wpm)) if words else 0


def sentences(text: str) -> List[str]:
    cleaned = normalise_whitespace(text)
    if not cleaned:
        return []
    parts: List[str] = []
    for block in cleaned.split("\n"):
        block = block.strip()
        if not block:
            continue
        parts.extend([s.strip() for s in SENTENCE_RE.split(block) if s.strip()])
    return parts


def summarise(text: str, max_sentences: int = 3, max_chars: int = 420) -> str:
    """Extractive summary: the leading sentences, truncated. Never generative."""
    picked: List[str] = []
    total = 0
    for sentence in sentences(text)[: max_sentences * 2]:
        if len(sentence) < 25:
            continue
        picked.append(sentence)
        total += len(sentence)
        if len(picked) >= max_sentences or total >= max_chars:
            break
    summary = " ".join(picked).strip()
    if len(summary) > max_chars:
        summary = summary[: max_chars - 1].rsplit(" ", 1)[0] + "…"
    return summary


def tokenise(text: str) -> List[str]:
    return [w.lower() for w in WORD_RE.findall(text or "")]


def keywords(text: str, top_n: int = 15) -> List[str]:
    counts = Counter(tok for tok in tokenise(text) if tok not in STOPWORDS and len(tok) > 3)
    return [word for word, _ in counts.most_common(top_n)]


def _trigger_pattern(trigger: str) -> re.Pattern:
    """Word-boundary matcher so short triggers ("ai", "us", "war") do not match inside words."""
    cached = _TRIGGER_CACHE.get(trigger)
    if cached is None:
        cached = re.compile(r"\b" + re.escape(trigger.strip()) + r"\b", re.IGNORECASE)
        _TRIGGER_CACHE[trigger] = cached
    return cached


# Words that shape a request without narrowing it. They are stripped from the query side
# only: an unmatched "tell" is rare in the corpus and would otherwise be scored as a highly
# informative term, refusing evidence that answers the actual question.
INSTRUCTION_WORDS = {
    "tell", "show", "give", "list", "find", "explain", "describe", "summarise", "summarize",
    "share", "provide", "outline", "detail", "discuss", "know", "want", "need", "please",
    "help", "look", "see", "get", "make", "write", "draft", "prepare",
    "what", "which", "who", "whom", "whose", "when", "where", "why", "how",
    "any", "some", "all", "every", "much", "many", "more", "most", "else", "also",
    "me", "us", "our", "my", "your", "their", "his", "her", "its",
    "thing", "things", "stuff", "work", "works", "done", "doing", "did", "does",
    "about", "regarding", "concerning", "related", "relating", "relate",
    "please", "kindly", "anything", "everything", "something", "info", "information",
    "overview", "summary", "brief", "point", "points", "part", "parts",
}


def theme_scores(text: str) -> Dict[str, int]:
    """Count word-boundary trigger hits per theme. Deterministic and inspectable."""
    body = text or ""
    scores: Dict[str, int] = {}
    for theme, triggers in TAXONOMY.items():
        hits = sum(len(_trigger_pattern(trigger).findall(body)) for trigger in triggers)
        if hits:
            scores[theme] = hits
    return scores


def detect_themes(text: str, min_hits: int = 1, top_n: int = 6) -> List[str]:
    """Map text onto the Takshashila research taxonomy using transparent keyword rules."""
    scores = theme_scores(text)
    ranked = sorted(
        ((theme, hits) for theme, hits in scores.items() if hits >= min_hits),
        key=lambda item: (-item[1], item[0]),
    )
    return [theme for theme, _ in ranked[:top_n]]


def weighted_themes(title: str, body: str, title_weight: int = 4, top_n: int = 6) -> List[str]:
    """Themes where title evidence counts more than body evidence."""
    combined: Dict[str, int] = {}
    for theme, hits in theme_scores(title or "").items():
        combined[theme] = combined.get(theme, 0) + hits * title_weight
    for theme, hits in theme_scores(body or "").items():
        combined[theme] = combined.get(theme, 0) + hits
    ranked = sorted(combined.items(), key=lambda item: (-item[1], item[0]))
    return [theme for theme, _ in ranked[:top_n]]


def extract_organisations(text: str) -> List[str]:
    lowered = (text or "").lower()
    return sorted({org for org in KNOWN_ORGS if org.lower() in lowered})


def extract_proper_nouns(text: str, top_n: int = 25) -> List[str]:
    """Capitalised-sequence heuristic. Cheap, offline, and flagged as heuristic."""
    candidates = Counter()
    for sentence in sentences(text):
        for match in PROPER_RE.findall(sentence):
            token = match.strip()
            if len(token) < 4 or token.lower() in STOPWORDS:
                continue
            if token.isupper() and len(token) > 6:
                continue
            candidates[token] += 1
    return [name for name, _ in candidates.most_common(top_n)]


def extract_urls(text: str) -> List[str]:
    return sorted(set(URL_RE.findall(text or "")))


def extract_emails(text: str) -> List[str]:
    return sorted(set(EMAIL_RE.findall(text or "")))


def extract_hashtags(text: str) -> List[str]:
    return sorted({tag.lower() for tag in re.findall(r"#(\w{2,40})", text or "")})


def snippet(text: str, query: str, width: int = 240) -> str:
    """Return a window of text around the first query term hit."""
    body = normalise_whitespace(text)
    if not body:
        return ""
    terms = [t for t in tokenise(query) if t not in STOPWORDS]
    lowered = body.lower()
    position = -1
    for term in terms:
        position = lowered.find(term)
        if position >= 0:
            break
    if position < 0:
        return body[:width] + ("…" if len(body) > width else "")
    start = max(0, position - width // 3)
    end = min(len(body), start + width)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(body) else ""
    return f"{prefix}{body[start:end].strip()}{suffix}"


def dedupe_preserve_order(items: Iterable[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        key = item.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item.strip())
    return out


def jaccard(a: Sequence[str], b: Sequence[str]) -> float:
    set_a, set_b = set(a), set(b)
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)
