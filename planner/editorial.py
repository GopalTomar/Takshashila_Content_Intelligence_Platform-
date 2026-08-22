"""Editorial decision engine for the weekly planner.

The planner used to ask "does this news article resemble one of our PDFs?" — a semantic
similarity match that let crime, sports, celebrity and human-interest stories onto the plan
whenever they happened to share a few words with an unrelated publication. This module makes
it ask the editor's question instead: *"is this worth publishing this week, and why?"*

It scores each candidate on a transparent set of editorial factors, classifies it into one
of exactly four buckets (Strong Recommendation / Worth Considering / Monitor / Ignore),
records **why** anything is rejected, infers the right in-house expert from who actually
writes on the theme, and clusters duplicate stories so the same event is recommended once
with several supporting sources rather than five times.

Everything here is additive: it consumes the existing correlation output
(`assess_policy_relevance`, `_source_tier`) and the analytics the planner already loads, and
returns plain dictionaries. No existing module is replaced.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from config.mission import mission_theme_priority
from database import db
from utils.text import dedupe_preserve_order, jaccard, tokenise

# --------------------------------------------------------------------------- #
# Off-topic category detection                                                 #
# --------------------------------------------------------------------------- #
# Stories in these categories are only publishable for Takshashila when they carry a genuine
# policy angle (a mission theme and real internal evidence). Without one they are noise —
# exactly the car-crash, murder, medal-tally and celebrity items that cluttered the roadmap.
_CATEGORY_MARKERS: Dict[str, Sequence[str]] = {
    "crime": [
        "killed", "murder", "arrest", "arrested", "rape", "assault", "bail", "accused",
        "molest", "kidnap", "abduct", "stabbed", "shot dead", "lynch", "gang", "loot",
        "robbery", "theft", "fraud", "scam", "cheated", "extortion", "custody",
    ],
    "accident": [
        "accident", "rams into", "collision", "crash", "derail", "drown", "fire breaks",
        "electrocut", "stampede", "fell", "falls to death", "washed away",
    ],
    "sports": [
        "commonwealth games", "olympics", "medal tally", "medal", "cricket", "ipl",
        "world cup", "tournament", "champion", "final", "wins gold", "wins silver",
        "batting", "bowling", "football", "fifa",
    ],
    "celebrity": [
        "actor", "actress", "film", "movie", "box office", "bollywood", "singer",
        "celebrity", "trailer", "web series", "reality show", "wedding", "divorce",
    ],
    "human_interest": [
        "viral", "internet reacts", "netizens", "watch:", "video:", "shocking",
        "heartwarming", "goes viral", "trolled", "slams", "reacts",
    ],
    "religion_local": [
        "yatra", "temple", "procession", "festival", "devotees",
    ],
}

# Terms that indicate a policy dimension even inside an otherwise off-topic story, so a
# "cyberattack", "drone strike" or "sports policy" item is not wrongly discarded.
_POLICY_SIGNALS = (
    "policy", "regulation", "bill", "act ", "governance", "government", "ministry",
    "parliament", "supreme court", "high court", "cyber", "drone", "satellite", "export",
    "semiconductor", "chip", "defence", "military", "nuclear", "space", "budget", "tax",
    "trade", "tariff", "diplomacy", "foreign", "china", "pakistan", "geopolitic",
    "artificial intelligence", " ai ", "data", "privacy", "spectrum", "census", "climate",
    "energy", "reform", "strategy", "security", "sanction", "treaty",
)

# Clickbait / low-signal headline patterns.
_CLICKBAIT_MARKERS = (
    "you won't believe", "shocking", "internet reacts", "netizens", "goes viral",
    "watch:", "here's how", "here's why", "you need to know", "will blow your mind",
    "gone wrong", "!!!", "???",
)

# Political rhetoric / reaction / low-substance framing. These are statements *about* politics
# (a party "calls for", "slams", "welcomes", a "row", a personal "rant") rather than a policy
# development a think tank can analyse. They matched abstract-noun publications in W32 (e.g.
# "Congress calls for defence of Constitution" → a Constitution-and-national-power paper) and
# reached Strong on wording overlap alone. They are never a "must-publish": capped below Strong,
# and recommended at all only with a genuinely strong, specific research match.
_RHETORIC_MARKERS = (
    "calls for", "slams", "hits out", "welcomes", "welcomed", "condemns", "condemned",
    "lashes out", "attacks", "accuses", "alleges", "alleged", "hits back", "rebuts",
    "demands", "urges", "warns", "rants", "rant ", "row:", "row over", "vs ", "targets",
    "flays", "blasts", "defends", "backs", "opposes", "boycott", "protest against",
    "faces allegations", "toeing the", "spirit of", "rebukes",
)


def is_political_rhetoric(headline: str, summary: str = "") -> bool:
    """Whether a headline is political reaction/rhetoric rather than a policy development."""
    blob = f" {(headline or '').lower()} {(summary or '').lower()} "
    return any(marker in blob for marker in _RHETORIC_MARKERS)


def detect_category(headline: str, summary: str = "") -> Optional[str]:
    """Return the off-topic category of a story, or None if it is ordinary policy news."""
    blob = f" {(headline or '').lower()} {(summary or '').lower()} "
    for category, markers in _CATEGORY_MARKERS.items():
        if any(marker in blob for marker in markers):
            return category
    return None


def has_policy_angle(article: Dict[str, Any], related_docs: Sequence[Any], strong_threshold: float = 0.45) -> bool:
    """Whether an off-topic story nonetheless has a real policy angle worth covering.

    True only when the article sits in a mission theme *and* has a genuine internal match —
    not merely a stray semantic resemblance to an unrelated PDF.
    """
    blob = f"{article.get('headline', '')} {article.get('summary', '')}".lower()
    if any(signal in blob for signal in _POLICY_SIGNALS):
        themes = db.loads(article.get("themes"), [])
        if any(mission_theme_priority(t) >= 0.5 for t in themes):
            best = max((_doc_score(d) for d in related_docs), default=0.0)
            return best >= strong_threshold
    return False


def is_clickbait(headline: str) -> bool:
    low = (headline or "").lower()
    return any(marker in low for marker in _CLICKBAIT_MARKERS)


# URL/source markers that identify an item as a photo/image caption rather than a news
# development. NASA's "Image of the Day" (…/image-detail/…) and ESA's Earth-observation
# imagery were entering the pool as high-trust "government" items and being pushed to Strong
# Recommendation on the strength of a shared theme tag alone — the W33 false positives
# ("Aurora Australis", "Soccer Meets Space Science", "Artemis III Crew Announced").
_IMAGERY_URL_MARKERS = (
    "/image-detail/", "/image-of-the-day", "/images/image", "iotd", "/photojournal/",
    "/gallery/", "/photo/", "/multimedia/imagegallery", "photojournal.jpl.nasa.gov",
)
_IMAGERY_SOURCE_TYPES = frozenset({"imagery", "image", "photo", "gallery"})


def is_newsworthy(article: Dict[str, Any]) -> bool:
    """Whether an item is an actual news development rather than a photo/image caption.

    A picture-of-the-day caption is not a development a think tank can explain: there is no
    event, claim or decision to react to. Such items are identified by their source type
    (an imagery feed) or by their URL (an image-detail/gallery permalink), both observable
    facts rather than guesses. Ordinary news — which is the overwhelming majority — is always
    newsworthy, so this gate is conservative and only removes the clear image-caption case.
    """
    source_type = (article.get("source_type") or "").strip().lower()
    if source_type in _IMAGERY_SOURCE_TYPES:
        return False
    url = (article.get("url") or "").lower()
    if any(marker in url for marker in _IMAGERY_URL_MARKERS):
        return False
    return True


# --------------------------------------------------------------------------- #
# Author expertise                                                             #
# --------------------------------------------------------------------------- #
# A modest curated map grounded in Takshashila's actual op-ed authorship, used only as a
# fallback. The data-driven map (below) takes precedence wherever the corpus has evidence.
CURATED_EXPERTISE: Dict[str, List[str]] = {
    "Semiconductors": ["Pranay Kotasthane", "Shobhankita Reddy", "Arjun Gargeyas"],
    "High-Tech Geopolitics": ["Pranay Kotasthane", "Arindam Goswami"],
    "Technology Policy": ["Mihir Mahajan", "Bharath Reddy"],
    "Artificial Intelligence": ["Bharath Reddy", "Mihir Mahajan", "Arindam Goswami"],
    "China Studies": ["Manoj Kewalramani", "Anushka Saxena", "Amit Kumar"],
    "Indo-Pacific": ["Vanshika Saraf", "Amit Kumar"],
    "Defence & Military": ["Anushka Saxena", "Adya Madhavan"],
    "Nuclear": ["Adya Madhavan", "Lokendra Sharma"],
    "Space": ["Ashwin Prasad Rao"],
    "Geospatial": ["Y Nithiyanandam", "Swathi Kalyani"],
    "Cybersecurity": ["Lokendra Sharma", "Karthik Bappanad"],
    "Health & Biosecurity": ["Shambhavi Naik"],
    "Economic Policy": ["Anupam Manur", "Arindam Goswami"],
    "Governance & Institutions": ["Mihir Mahajan"],
    "Climate & Energy": ["Bhumika Sevkani", "Anwesha Sen"],
    "Neighbourhood": ["Aishwaria Sonavane"],
    "West Asia": ["Anil Raman", "Yusuf Unjhawala"],
}

_GENERIC_AUTHOR_TOKENS = {"takshashila", "institution", "team", "staff", "unassigned", "admin", "inc",
                          "editor", "editorial", "guest", "author", "contributor", "communications"}
_STOP_AUTHORS = re.compile(r"\d")


def _clean_author(name: Optional[str]) -> Optional[str]:
    """Return a plausible researcher name, or None.

    Rejects blanks, numbered/junk strings, generic role words, and bare single tokens
    (e.g. 'Winona') that slipped through before — an in-house expert byline is a real
    person's full name, so at least two name tokens are required.
    """
    if not name:
        return None
    name = str(name).strip().strip(";,")
    if not name or _STOP_AUTHORS.search(name):
        return None
    tokens = name.split()
    lowered = {t.lower() for t in tokens}
    if lowered & _GENERIC_AUTHOR_TOKENS:
        return None
    if len(tokens) < 2 or len(tokens) > 5:
        return None            # a credible byline is a full name, not a lone first name
    if len(tokens[-1]) < 3:    # surname must be a real word, not a stray initial
        return None
    return name


def author_expertise_map() -> Dict[str, Dict[str, int]]:
    """Build theme → {author: count} from who actually writes on each theme in the corpus.

    Evidence is drawn from op-ed bylines, LinkedIn authorship and any authored documents,
    so the mapping reflects the institution's real division of labour and updates itself as
    the knowledge base grows. It is cached on the DB connection for the process lifetime.
    """
    theme_authors: Dict[str, Dict[str, int]] = {}

    def add(theme: str, author: Optional[str], weight: int = 1) -> None:
        author = _clean_author(author)
        if not theme or not author:
            return
        theme_authors.setdefault(theme, {})
        theme_authors[theme][author] = theme_authors[theme].get(author, 0) + weight

    try:
        for row in db.query(
            "SELECT author, themes, metadata FROM documents "
            "WHERE author IS NOT NULL AND author != '' AND source_type IN ('website','pdf') "
            "AND (department IS NULL OR department != 'Communications')"
        ):
            authors = str(row["author"])
            for single in re.split(r"[,;]", authors):
                for theme in db.loads(row["themes"], []):
                    add(theme, single, weight=2)
    except Exception:  # a schema without these columns must not break planning
        pass
    return theme_authors


def infer_author(themes: Sequence[str], keywords: Optional[Sequence[str]] = None) -> str:
    """Infer the most suitable in-house expert for a set of themes.

    Prefers the author with the strongest track record on the candidate's themes in the
    corpus; falls back to the curated map; returns the honest "Unassigned" sentinel only when
    no expert can be identified.
    """
    themes = [t for t in (themes or []) if t]
    data_map = author_expertise_map()

    tally: Dict[str, int] = {}
    for theme in themes:
        for author, count in data_map.get(theme, {}).items():
            tally[author] = tally.get(author, 0) + count
    if tally:
        best = max(tally.items(), key=lambda kv: kv[1])
        if best[1] > 0:
            return best[0]

    for theme in themes:
        for author in CURATED_EXPERTISE.get(theme, []):
            return author
    return "Unassigned — no in-house expert identified for this theme"


# --------------------------------------------------------------------------- #
# Internal knowledge priority & minimum-evidence gate                          #
# --------------------------------------------------------------------------- #
# The pipeline must recommend content only when Takshashila's *own research* supports it.
# These helpers rank evidence in the priority the editor asked for — publications and website
# articles first, LinkedIn last — and decide whether a story has a genuine internal research
# base or merely a loose LinkedIn/calendar coincidence.

EVIDENCE_PRIORITY = {"publication": 1, "oped": 2, "podcast": 3, "event": 4, "linkedin": 5, "news": 6}
RESEARCH_SOURCE_TYPES = frozenset({"pdf", "website", "blog", "report"})


def evidence_kind(citation: Dict[str, Any], oped_uuids: Optional[set] = None) -> str:
    """Classify a retrieved match into an evidence kind for prioritisation."""
    stype = (citation.get("source_type") or "").lower()
    if stype == "linkedin":
        return "linkedin"
    if stype == "calendar":
        return "event"
    if oped_uuids and citation.get("doc_uuid") in oped_uuids:
        return "oped"
    if stype in RESEARCH_SOURCE_TYPES:
        return "publication"
    return "news"


def is_internal_noise_text(text: str, noise_markers: Sequence[str]) -> bool:
    """Whether a piece of evidence is internal operational noise that must never appear in a
    content recommendation — office holidays, TankScrub/RedScrub, Research++ brainstorms,
    stand-ups, PGP workshop logistics. Reuses the planner's event-noise list plus markers
    specific to internal LinkedIn/calendar chatter."""
    low = f" {(text or '').lower()} "
    extra = ("tankscrub", "redscrub", "research++", "office holiday", "thursdaysattakshashila",
             "barcamp", "masterclass session", "brainstorming", "meetup", "opentakshashila")
    for marker in list(noise_markers) + list(extra):
        marker = str(marker).strip().lower()
        if marker and marker in low:
            return True
    return False


def _title_overlap(a: str, b: str) -> int:
    ta = {t for t in tokenise(a) if len(t) > 3 and t not in _DUP_STOP}
    tb = {t for t in tokenise(b) if len(t) > 3 and t not in _DUP_STOP}
    return len(ta & tb)


# Generic policy vocabulary that is too common to prove two texts are about the *same* thing.
_GENERIC_TOPIC_WORDS = {
    "policy", "india", "indian", "government", "national", "economic", "economy", "state",
    "public", "strategy", "strategic", "development", "report", "paper", "brief", "study",
    "analysis", "discussion", "document", "framework", "sector", "sectoral", "issue",
    "takshashila", "institution", "programme", "program", "system", "approach", "council",
}

# Broad *field* words that name a domain, not a specific subject. Two texts sharing only these
# are filed under the same theme but are not about the same thing — "Defence news → Defence
# paper", "China news → China paper" is exactly the generic overlap Pranay says is NOT a
# research connection. These are excluded when testing for a concrete, specific subject match,
# so a recommendation must share a real entity/concept (Makkah, FCRA, JPSC, census, semiconductor)
# and not merely a domain label. Kept separate from the pinned relevance vocabulary above.
_BROAD_FIELD_WORDS = {
    "defence", "defense", "military", "militaries", "security", "war", "wars", "warfare",
    "navy", "naval", "navies", "army", "armies", "forces", "force", "troops", "weapon", "weapons",
    "china", "chinese", "beijing", "pakistan", "pakistani", "america", "american", "russia",
    "russian", "moscow", "washington", "europe", "european", "asia", "asian",
    "governance", "governments", "minister", "ministry", "ministries", "parliament", "parliamentary",
    "court", "courts", "judge", "judges", "judicial", "judiciary", "election", "elections",
    "electoral", "constitution", "constitutional", "democracy", "democratic", "bill", "bills",
    "act", "acts", "law", "laws", "legal", "legislation", "legislative", "regulation", "regulatory",
    "political", "politics", "politician", "trade", "market", "markets", "economics", "fiscal",
    "climate", "energy", "environment", "environmental", "nuclear", "space", "satellite",
    "cyber", "cybersecurity", "digital", "technology", "technologies", "artificial", "intelligence",
    "diplomacy", "diplomatic", "foreign", "geopolitics", "geopolitical", "international",
    "global", "regional", "bilateral", "multilateral", "health", "biosecurity", "education",
    "skilling", "urban", "infrastructure", "agriculture", "agricultural", "governmental",
    "protest", "protests", "police", "policing", "students", "student", "university", "college",
    "affairs", "relations", "geospatial", "posture", "capacity", "institutional",
    # Broad activity/process nouns — an "exercise", "reform", "meeting" or "party" in common is
    # not a shared subject (an India–US naval *exercise* is not China's military *exercises*).
    "exercise", "exercises", "drill", "drills", "reform", "reforms", "meeting", "meetings",
    "summit", "convention", "talks", "dialogue", "deal", "pact", "agreement", "accord",
    "party", "crime", "criminal", "violence", "march", "rally", "movement", "scheme",
    "award", "awards", "review", "plan", "project", "conference", "event", "visit", "meet",
    "week", "day", "year", "report", "statement", "remarks", "comments", "doctrine",
    # Month names (a shared month is never a subject).
    "january", "february", "march", "april", "june", "july", "august", "september",
    "october", "november", "december",
}

# Country / region / state / city names. A shared *place* name is a real subject match only when
# the publication is actually about that place (its title names it) — otherwise it is an
# incidental mention (a fiscal-policy paper that references Japan is not about Japan's monarchy).
_PLACE_WORDS = {
    "japan", "japanese", "korea", "korean", "vietnam", "philippines", "philippine", "taiwan",
    "taiwanese", "indonesia", "malaysia", "singapore", "myanmar", "bangladesh", "nepal",
    "bhutan", "afghanistan", "iran", "iranian", "iraq", "israel", "israeli", "gaza", "palestine",
    "saudi", "qatar", "yemen", "syria", "lebanon", "turkey", "ukraine", "ukrainian", "france",
    "french", "germany", "german", "britain", "british", "australia", "canada", "brazil",
    "srilanka", "lanka", "maldives", "mauritius", "africa", "gulf", "makkah", "mecca",
    "kerala", "karnataka", "tamil", "telangana", "andhra", "maharashtra", "gujarat", "punjab",
    "haryana", "rajasthan", "bihar", "jharkhand", "odisha", "assam", "manipur", "mizoram",
    "nagaland", "tripura", "sikkim", "uttarakhand", "himachal", "kashmir", "jammu", "ladakh",
    "bengal", "chhattisgarh", "goa", "delhi", "mumbai", "bengaluru", "bangalore", "chennai",
    "kolkata", "hyderabad", "kochi", "vellore", "vizag", "visakhapatnam", "madurai", "thalassery",
    "kannur", "amaravati", "tirupati",
}


def _significant_tokens(*texts: str) -> set:
    """Content-bearing tokens (length >= 5, not generic policy vocabulary) that actually
    identify a subject — used to test whether a news item and a publication are about the
    *same thing*, not merely filed under the same broad theme."""
    out: set = set()
    for text in texts:
        for token in tokenise(text or ""):
            if len(token) >= 5 and token not in _GENERIC_TOPIC_WORDS and token not in _DUP_STOP:
                out.add(token)
    return out


def _topic_overlap(article: Dict[str, Any], pub: Dict[str, Any]) -> int:
    a = _significant_tokens(article.get("headline", ""), article.get("summary", ""))
    p = _significant_tokens(pub.get("title", ""), " ".join(pub.get("keywords") or []))
    return len(a & p)


def _subject_tokens(*texts: str) -> set:
    """Content-bearing tokens (length >= 4, not generic policy vocabulary) that identify a
    subject. Slightly more lenient than `_significant_tokens` (which the pinned relevance
    tests fix at length 5) so short but decisive subject words like "chip" count when deciding
    whether a Strong Recommendation is about the same subject as its supporting publication.
    """
    out: set = set()
    for text in texts:
        # Filename-style titles ("Congress-Iran-War", "TDD_Information_warfare.pdf") carry their
        # subject in hyphen/underscore/dot-separated parts; split them so those words are visible.
        normalised = re.sub(r"[-_/.]+", " ", text or "")
        for token in tokenise(normalised):
            if (len(token) >= 4 and token not in _GENERIC_TOPIC_WORDS
                    and token not in _BROAD_FIELD_WORDS and token not in _DUP_STOP):
                out.add(token)
    return out


def shared_subject_terms(article: Dict[str, Any], docs: Sequence[Dict[str, Any]]) -> set:
    """The specific subject terms (entities/concepts, excluding broad field words) shared by the
    article and at least one non-junk supporting document.

    A shared *place* name (Japan, Iran, Kerala…) counts only when the publication's **title** is
    about that place — an incidental keyword mention is not a subject match (a fiscal-policy paper
    that references Japan does not explain Japan's monarchy). Non-place subject terms count from
    the title or the keywords. A non-empty result is what makes a connection *specific* rather
    than a same-theme or same-country coincidence.
    """
    headline = article.get("headline", "") or ""
    article_tokens = _subject_tokens(headline, article.get("summary", "") or "")
    shared: set = set()
    for doc in docs:
        pub = doc if isinstance(doc, dict) else {
            "title": _doc_field(doc, "title"), "keywords": _doc_field(doc, "keywords") or []
        }
        title = str(pub.get("title") or "")
        if is_junk_title(title):
            continue
        title_tokens = _subject_tokens(title)
        pub_tokens = title_tokens | _subject_tokens(" ".join(pub.get("keywords") or []))
        for term in (article_tokens & pub_tokens):
            if term in _PLACE_WORDS and term not in title_tokens:
                continue  # place mentioned only in keywords/body — incidental, not the subject
            shared.add(term)
    return shared


def has_concrete_subject_overlap(article: Dict[str, Any], docs: Sequence[Dict[str, Any]]) -> bool:
    """Whether at least one supporting document is about the *same specific subject* as the
    article — a shared specific entity/concept (not a broad field word, and not merely an
    incidental country mention) or a strong title overlap — rather than a theme/keyword
    coincidence with a confident semantic score.

    This is a hard requirement for *any* recommendation. A cross-subject match that shares only a
    domain label, a broad activity noun, or a country the publication is not actually about has no
    specific research connection and is rejected, per Pranay's "no forced matching" rule.
    """
    headline = article.get("headline", "") or ""
    for doc in docs:
        pub = doc if isinstance(doc, dict) else {
            "title": _doc_field(doc, "title"), "keywords": _doc_field(doc, "keywords") or []
        }
        title = str(pub.get("title") or "")
        if is_junk_title(title):
            continue
        if _title_overlap(headline, title) >= 2:
            return True
    return bool(shared_subject_terms(article, docs))


def publication_is_relevant(article: Dict[str, Any], pub: Dict[str, Any], min_score: float = 0.30) -> bool:
    """Topic-compatibility check: a publication supports a news item only when they are about
    the *same subject*, not merely filed under the same broad theme.

    A shared coarse theme label (e.g. both "Economic Policy") is necessary context but is not
    sufficient — a Kerala disaster-resilience story and a Sectoral-Plurilateral-Blocs paper
    share that label yet nothing else. Relevance therefore requires a shared theme **and**
    concrete content-word overlap (shared entities/keywords) or a strong reranker score; or,
    absent theme data, strong lexical overlap on its own.
    """
    a_themes = {t for t in db.loads(article.get("themes"), []) if t}
    p_themes = {t for t in (pub.get("themes") or []) if t}
    overlap = _topic_overlap(article, pub)
    score = float(pub.get("rerank_score", pub.get("score", 0.0)) or 0.0)
    if a_themes and p_themes:
        if a_themes & p_themes:
            # Same theme AND same subject (shared content word) or a confident reranker match.
            return overlap >= 1 or score >= 0.55
        # Different theme labels: news theme classification is coarse and sometimes wrong, so
        # strong, concrete subject overlap (>= 2 shared content words) can still prove the two
        # are about the same thing (e.g. a disaster-resilience story and a water-management
        # paper both filed under different themes). A weak match across themes is rejected.
        return overlap >= 2
    # No theme information on one side: require clear lexical overlap to accept.
    return overlap >= 2 or _title_overlap(article.get("headline", ""), pub.get("title", "")) >= 2


_JUNK_TITLE_MARKERS = (
    "powerpoint presentation", "microsoft word", "untitled", "slide ", "presentation1",
    "document1", "final draft", ".docx", ".pptx", "print", "layout 1",
    ".cdr", ".ai", ".psd", ".indd", ".tif", ".tiff",   # design source files, not readable titles
    "corel", "coreldraw", "publication1", "book1", "sheet1", "new microsoft",
    "slidedoc", "slide doc", "slidedeck", "slide deck", "final final", "copy of ", "draft ",
    "untitled", "notes", "scratch",
)

# Generic template / cover titles that identify no subject (a PDF whose embedded title is a
# house template, e.g. "Takshashila 3.0", "Anushka book 3 Sets"). These must not be shown as
# the supporting publication; the URL-slug title is used instead where available.
_GENERIC_TITLE_RE = re.compile(
    r"^(takshashila\s*\d+(\.\d+)?|book\s*\d*|[a-z]+\s+book(\s+\d+)?(\s+sets?)?|sets?|"
    r"cover(\s*page)?|template|draft|version\s*\d+|v\d+(\.\d+)?)$",
    re.IGNORECASE,
)
# Mojibake / replacement characters that mean the title was mis-decoded.
_MOJIBAKE_RE = re.compile(r"[\ufffd\u25a0\u25a1]{2,}|Ã.|â€|Â.")


def is_junk_title(title: Optional[str]) -> bool:
    """Whether a document's title is a useless auto-extracted artefact (e.g. 'PowerPoint
    Presentation', a '.cdr' design file, a mojibake string, or a house template like
    'Takshashila 3.0') that must never be shown as the supporting publication."""
    if not title or not title.strip():
        return True
    low = title.strip().lower()
    if len(low) < 4:
        return True
    if _MOJIBAKE_RE.search(title):
        return True
    if _GENERIC_TITLE_RE.match(title.strip()):
        return True
    return any(marker in low for marker in _JUNK_TITLE_MARKERS)


def readable_title(title: Optional[str]) -> str:
    """Turn a filename-style title into something a marketer can read.

    "TDD-FiscalConsolidationKeytoGrowth-MVN-July2014.pdf" → "Fiscal Consolidation Key to
    Growth". Descriptive titles are returned unchanged. Used only for display in the roadmap so
    references are human-readable (Pranay's requirement), never for matching.
    """
    if not title:
        return ""
    text = str(title).strip()
    # Already human-readable (has spaces and no filename cruft): leave it.
    if " " in text and not re.search(r"\.(pdf|docx?|pptx?)$", text, re.I) and "-" not in text.split(" ")[0]:
        return text
    # Strip a file extension and a leading house code (TDD-, TPP-, TDS-, NP_, TSA-…).
    text = re.sub(r"\.(pdf|docx?|pptx?|html?)$", "", text, flags=re.I)
    text = re.sub(r"^\d{6,8}[-_ ]+", "", text)  # leading yyyymmdd code
    text = re.sub(r"^(TDD|TPP|TDS|TSA|TDFG|TBLP|NP|MJ|AWC)[-_ ]+", "", text, flags=re.I)
    # Drop trailing author-initial / date codes: -MVN-July2014, -MC-AP-DJ-2018-03, -20052026,
    # -July2014.
    text = re.sub(r"[-_ ]+([A-Za-z]{1,4}[-_ ]+)*"
                  r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)?[a-z]*\d{2,8}([-_ ]\d{1,2})*$",
                  "", text, flags=re.I)
    text = re.sub(r"[-_]+", " ", text)
    # Split camelCase / TitleCaseRuns into words.
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text) < 3:
        return str(title).strip()
    # Title-case only all-lower or all-upper fragments; keep existing mixed case.
    words = [w if any(c.islower() for c in w) and any(c.isupper() for c in w) else w.capitalize()
             for w in text.split(" ")]
    return " ".join(words)


def _normalise_pub_title(title: str, url: str = "") -> str:
    """A comparison key that treats the PDF and website versions of one publication as equal.

    The two formats share a URL slug (…/20260125-Sectoral-Plurilateral-Blocs.pdf and
    …/20260125-Sectoral-Plurilateral-Blocs.html) even when their display titles differ, so the
    slug is the reliable key; the cleaned title is the fallback when no URL is present.
    """
    def _clean(text: str) -> str:
        text = (text or "").strip().lower()
        text = re.sub(r"\.(pdf|html?|docx?|pptx?)$", "", text)
        text = re.sub(r"^\d{6,8}[-_ ]+", "", text)      # drop leading yyyymmdd- prefixes
        text = re.sub(r"[-_]", " ", text)
        text = re.sub(r"[^a-z0-9]+", " ", text).strip()
        return text

    if url:
        slug = url.rsplit("/", 1)[-1]
        slug = _clean(slug)
        if slug:
            return slug
    return _clean(title)


def dedupe_publications(pubs: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collapse the PDF and website versions of the same publication into one, preferring the
    PDF (the citable artefact), then the higher score. Junk-titled docs are kept only if no
    clean-titled version of the same publication exists."""
    best: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for pub in pubs:
        key = _normalise_pub_title(pub.get("title", ""), pub.get("url", ""))
        if not key:
            key = (pub.get("url") or pub.get("title") or "").lower()
        if key not in best:
            best[key] = pub
            order.append(key)
            continue
        incumbent = best[key]
        if _prefer_publication(pub, incumbent):
            best[key] = pub
    return [best[k] for k in order]


def _prefer_publication(candidate: Dict[str, Any], incumbent: Dict[str, Any]) -> bool:
    cand_pdf = (candidate.get("url") or "").lower().endswith(".pdf")
    inc_pdf = (incumbent.get("url") or "").lower().endswith(".pdf")
    cand_junk = is_junk_title(candidate.get("title"))
    inc_junk = is_junk_title(incumbent.get("title"))
    if inc_junk != cand_junk:
        return not cand_junk  # prefer the non-junk title
    if cand_pdf != inc_pdf:
        return cand_pdf       # prefer the PDF artefact
    return float(candidate.get("rerank_score", candidate.get("score", 0)) or 0) > float(
        incumbent.get("rerank_score", incumbent.get("score", 0)) or 0
    )


def qualifying_publications(article: Dict[str, Any], pubs: Sequence[Dict[str, Any]], min_score: float = 0.30) -> List[Dict[str, Any]]:
    """The de-duplicated subset of retrieved publications that genuinely support the article."""
    relevant = [p for p in pubs if publication_is_relevant(article, p, min_score=min_score)]
    return dedupe_publications(relevant)


def infer_author_from_docs(docs: Sequence[Dict[str, Any]], themes: Sequence[str]) -> str:
    """Prefer the author(s) of the actually-cited Takshashila research; fall back to the theme
    expertise map, then to 'Unassigned'. Grounds the suggested expert in the cited work rather
    than in whoever posted a loosely-related update."""
    tally: Dict[str, int] = {}
    for doc in docs:
        author = _clean_author(doc.get("author"))
        if not author:
            continue
        for single in re.split(r"[,;]", author):
            single = single.strip()
            if _clean_author(single):
                tally[single] = tally.get(single, 0) + 1
    if tally:
        return max(tally.items(), key=lambda kv: kv[1])[0]
    return infer_author(themes)


# --------------------------------------------------------------------------- #
# Editorial scoring and bucketing                                              #
# --------------------------------------------------------------------------- #

BUCKET_STRONG = "Strong Recommendation"
BUCKET_CONSIDER = "Worth Considering"
BUCKET_MONITOR = "Monitor"
BUCKET_IGNORE = "Ignore"

# Editorial factor weights (positives). Source quality is a *major* signal (Pranay's ask):
# it is second only to Takshashila's own overlap and research depth, so one flagship article
# genuinely outranks several weak aggregator pieces.
# Editorial factor weights (positives). Rebalanced after Pranay's W32/W33 review: the quality
# of the *research match* dominates, so a weak/forced connection can no longer be lifted to a
# recommendation by a fresh, high-trust source alone. Source quality still matters but is no
# longer near-decisive; engagement analytics are deliberately a minor, secondary factor.
_WEIGHTS = {
    "takshashila_overlap": 0.30,   # how well the news matches actual Takshashila research — dominant
    "policy_relevance": 0.14,      # mission-blended theme fit
    "mission_alignment": 0.14,     # is this a theme the institution actually prioritises
    "research_depth": 0.10,        # how much internal work exists to build on
    "source_quality": 0.12,        # reliable source — matters, but not decisive
    "current_importance": 0.10,    # the news must genuinely be current/important
    "public_interest": 0.04,
    "expected_engagement": 0.03,   # analytics: secondary, never the reason to select a topic
    "novelty": 0.03,
}


def _doc_score(doc: Any) -> float:
    if isinstance(doc, dict):
        return float(doc.get("rerank_score", doc.get("score", 0.0)) or 0.0)
    return float(getattr(doc, "score", 0.0) or 0.0)


def _doc_field(doc: Any, field_name: str) -> Any:
    if isinstance(doc, dict):
        return doc.get(field_name)
    return getattr(doc, field_name, None)


def _expected_engagement(themes: Sequence[str], analytics: Dict[str, Any]) -> Tuple[float, Optional[str]]:
    rows = {row["theme"]: row for row in analytics.get("themes", [])}
    page_median = float(analytics.get("summary", {}).get("median_engagement_rate", 0.0) or 0.0) or 0.05
    best = 0.0
    label = None
    for theme in themes:
        row = rows.get(theme)
        if row and row.get("measured", 0) >= 3:
            ratio = float(row["median_engagement_rate"]) / (page_median * 2)
            if ratio > best:
                best, label = min(1.0, ratio), theme
    return best, label


@dataclass
class EditorialAssessment:
    article_id: str
    headline: str
    bucket: str
    score: float
    components: Dict[str, float]
    penalties: Dict[str, float]
    rejection_reason: Optional[str]
    confidence: str
    category: Optional[str]
    mission_area: Optional[str]
    suggested_expert: str
    why_now: str
    why_takshashila: str
    keywords: List[str] = field(default_factory=list)
    # --- v17 editorial intelligence (all optional; older callers unaffected) ---
    confidence_breakdown: Dict[str, int] = field(default_factory=dict)
    overall_confidence: Optional[int] = None
    editorial_angle: Optional[str] = None
    editorial_priority: Optional[str] = None      # P0 / P1 / P2 / P3
    expert_reason: Optional[str] = None
    marketing_brief: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        from dataclasses import asdict

        return asdict(self)


# Per-mission editorial framing: turns a news headline into "what Takshashila should say".
_ANGLE_LENS = {
    "Semiconductors": "what it reveals about India's chip sovereignty and supply-chain resilience",
    "High-Tech Geopolitics": "what it means for India's technology sovereignty and strategic autonomy",
    "Artificial Intelligence": "what it means for India's sovereign AI capability and governance choices",
    "Technology Policy": "what it means for India's digital-governance and regulatory choices",
    "China Studies": "how India should read Beijing's move and what it implies for the neighbourhood",
    "Indo-Pacific": "what it means for India's Indo-Pacific strategy and partnerships",
    "Defence & Military": "what it reveals about India's defence posture and hard-power choices",
    "Nuclear": "what it means for deterrence stability and India's nuclear policy",
    "Space": "what it signals for India's space strategy and commercial-space ambitions",
    "Geospatial": "how geospatial evidence reframes the debate and what the data actually shows",
    "Cybersecurity": "what it means for India's cyber resilience and digital-security policy",
    "Health & Biosecurity": "what it means for India's health-security and biosecurity preparedness",
    "Economic Policy": "what the economic logic is and what India's policy response should be",
    "Governance & Institutions": "what it reveals about India's state capacity and institutional design",
    "Climate & Energy": "what it means for India's energy transition and climate strategy",
    "Neighbourhood": "how it reshapes India's neighbourhood policy and regional strategy",
    "West Asia": "what it means for India's West Asia interests and strategic exposure",
    "Education & Skilling": "what it implies for India's human-capital and skilling agenda",
}

_AUDIENCE_BY_MISSION = {
    "Semiconductors": "Industry, policymakers and technology journalists",
    "Artificial Intelligence": "Policymakers, technologists and media",
    "Defence & Military": "Strategic-affairs community, media and policymakers",
    "Nuclear": "Strategic-affairs community and policymakers",
    "China Studies": "Policymakers, foreign-policy watchers and media",
    "Economic Policy": "Policymakers, economists and business media",
    "Climate & Energy": "Policymakers, industry and climate press",
    "Geospatial": "Researchers, policymakers and data journalists",
    "Neighbourhood": "Foreign-policy community and media",
    "West Asia": "Foreign-policy community and media",
}


def _editorial_angle(headline: str, mission_area: Optional[str], shared_terms: Optional[set] = None) -> str:
    """Takshashila's perspective on the story — not a restatement of the news. When the specific
    subject shared with the cited research is known, the angle names it, so it is a real
    connection rather than a generic domain framing stamped on every story."""
    subject = (headline or "").strip().rstrip(".")
    if len(subject) > 90:
        subject = subject[:88].rsplit(" ", 1)[0] + "…"
    terms = [t for t in sorted(shared_terms or set()) if len(t) > 3][:2]
    if terms:
        joined = " and ".join(terms)
        return f"Beyond the headline on {subject}: how Takshashila's research on {joined} informs it."
    lens = _ANGLE_LENS.get(mission_area or "", "what it means for Indian public policy")
    return f"Beyond the headline on {subject}: {lens}."


def _confidence_breakdown(positives: Dict[str, float], has_pub: bool, best_doc: float) -> Tuple[Dict[str, int], int]:
    """Explainable, per-factor confidence (0–100) instead of a bare 'High'.

    Each factor is a percentage a marketer can read; the overall is their evidence-weighted
    blend, so the number is auditable rather than asserted."""
    research_match = int(round(100 * min(1.0, best_doc if best_doc else positives["takshashila_overlap"])))
    breakdown = {
        "Research match": int(round(100 * positives["takshashila_overlap"])),
        "Topic compatibility": research_match if has_pub else 0,
        "Mission alignment": int(round(100 * positives["mission_alignment"])),
        "Source quality": int(round(100 * positives["source_quality"])),
        "News importance": int(round(100 * positives["current_importance"])),
        "Freshness": int(round(100 * positives["current_importance"])),
    }
    weights = {"Research match": 0.30, "Topic compatibility": 0.25, "Mission alignment": 0.15,
               "Source quality": 0.15, "News importance": 0.10, "Freshness": 0.05}
    overall = int(round(sum(breakdown[k] * w for k, w in weights.items())))
    return breakdown, overall


def _editorial_priority(bucket: str, current_importance: float) -> str:
    """Map bucket + freshness to an editorial priority the team can action."""
    if bucket == BUCKET_STRONG and current_importance >= 0.8:
        return "P0 — publish immediately"
    if bucket == BUCKET_STRONG:
        return "P1 — today"
    if bucket == BUCKET_CONSIDER:
        return "P2 — this week"
    return "P3 — evergreen"


def editorial_assessment(
    article: Dict[str, Any],
    policy: Dict[str, Any],
    related_docs: Sequence[Any],
    analytics: Dict[str, Any],
    novelty: float = 1.0,
    has_publication_evidence: bool = True,
    research_docs: Optional[Sequence[Any]] = None,
) -> EditorialAssessment:
    """Assess one candidate article and return its editorial score, bucket and rationale.

    ``has_publication_evidence`` is the minimum-evidence gate: when False (only LinkedIn or
    calendar matched, or no *topically relevant* Takshashila publication), the story can never
    become a recommendation, however high its other factors — the pipeline does not recommend
    content without an internal research base. ``research_docs`` (publications and op-eds only)
    is what the "closest match", confidence and suggested expert are drawn from, so LinkedIn
    text can no longer masquerade as the supporting publication.
    """
    headline = article.get("headline", "") or ""
    summary = article.get("summary", "") or ""
    themes = db.loads(article.get("themes"), [])
    components = policy.get("components", {}) if policy else {}
    # Evidence for gating/rationale is the research subset when supplied; otherwise all matches.
    evidence_docs = list(research_docs) if research_docs is not None else list(related_docs)

    # Positive factors, each in [0, 1].
    policy_relevance = float(components.get("theme_fit", 0.0))
    takshashila_overlap = float(components.get("research_match", 0.0))
    research_depth = float(components.get("internal_depth", 0.0))
    source_quality = float(components.get("source_quality", 0.55))
    current_importance = float(components.get("recency", 0.5))
    mission_alignment = max((mission_theme_priority(t) for t in themes), default=0.3)
    expected_engagement, engagement_theme = _expected_engagement(themes, analytics)

    # Public interest: a light heuristic — mission themes plus breadth of coverage.
    public_interest = min(1.0, 0.4 * mission_alignment + 0.6 * min(1.0, len(related_docs) / 4.0))

    positives = {
        "policy_relevance": policy_relevance,
        "takshashila_overlap": takshashila_overlap,
        "research_depth": research_depth,
        "source_quality": source_quality,
        "current_importance": current_importance,
        "public_interest": public_interest,
        "expected_engagement": expected_engagement,
        "novelty": max(0.0, min(1.0, novelty)),
        "mission_alignment": mission_alignment,
    }
    base = sum(_WEIGHTS[k] * positives[k] for k in _WEIGHTS)

    # Penalties.
    category = detect_category(headline, summary)
    newsworthy = is_newsworthy(article)
    rhetoric = is_political_rhetoric(headline, summary)
    policy_angle = has_policy_angle(article, related_docs)
    best_doc = max((_doc_score(d) for d in evidence_docs), default=0.0)
    strong_evidence = has_publication_evidence and (best_doc >= 0.45 or len(evidence_docs) >= 2)
    research_match = float(components.get("research_match", takshashila_overlap))
    # A Strong Recommendation needs a genuinely strong research match (0.70). A 0.55–0.68
    # semantic score is a topical neighbour, not a specific research connection, and can no
    # longer reach Strong on the strength of a mission-central theme. Worth-Considering keeps a
    # lower floor so real-but-secondary links still surface.
    strong_research = research_match >= 0.70
    consider_research = research_match >= 0.50
    strong_mission = mission_alignment >= 0.55
    # The specific subject terms shared by the story and its best supporting research. Empty
    # means the only thing in common is a broad field label — a forced match.
    shared_terms = shared_subject_terms(article, evidence_docs)
    subject_overlap = has_concrete_subject_overlap(article, evidence_docs)

    penalties: Dict[str, float] = {}
    if category and not policy_angle:
        penalties["off_topic"] = 0.5
    if is_clickbait(headline):
        penalties["clickbait"] = 0.15
    if not strong_evidence:
        penalties["low_evidence"] = 0.2
    penalties["duplicate"] = round((1.0 - max(0.0, min(1.0, novelty))) * 0.3, 3)

    score = max(0.0, min(1.0, base - sum(penalties.values())))

    # Bucketing with hard editorial gates.
    rejection_reason = None
    if not newsworthy:
        bucket = BUCKET_IGNORE
        rejection_reason = (
            "Image or photo caption, not a news development — there is no event, claim or "
            "decision to explain, so it is not a basis for content."
        )
    elif category and not policy_angle:
        bucket = BUCKET_IGNORE
        rejection_reason = f"{category.replace('_', ' ').title()} story with no policy angle for Takshashila."
    elif not related_docs:
        bucket = BUCKET_IGNORE
        rejection_reason = "No internal Takshashila work connects to this story."
    elif not has_publication_evidence:
        # Only LinkedIn posts / calendar items — no publication or op-ed. The most fundamental
        # reason, reported before subject specificity.
        bucket = BUCKET_IGNORE
        rejection_reason = (
            "No Takshashila publication or op-ed supports this — LinkedIn or calendar mentions "
            "alone are not an internal research base."
        )
    elif not subject_overlap:
        # The story and its nearest research share only a broad field label (e.g. both
        # "Defence"), not a specific subject. This is the forced match Pranay wants gone.
        bucket = BUCKET_IGNORE
        rejection_reason = (
            "Generic topic overlap only — the nearest Takshashila work shares a broad theme "
            "but no specific subject, finding or framework that speaks to this event."
        )
    elif not consider_research:
        bucket = BUCKET_IGNORE
        rejection_reason = (
            "Weak research connection — the match to Takshashila's work is too loose to build "
            "an authoritative explainer on."
        )
    elif not strong_evidence and score < 0.42:
        bucket = BUCKET_MONITOR if score >= 0.3 else BUCKET_IGNORE
        if bucket == BUCKET_IGNORE:
            rejection_reason = "Weak semantic match only — no strong publication, expert or op-ed supports it."
    elif score >= 0.60 and strong_evidence and strong_research and strong_mission:
        bucket = BUCKET_STRONG
    elif score >= 0.44:
        bucket = BUCKET_CONSIDER
    elif score >= 0.30:
        bucket = BUCKET_MONITOR
    else:
        bucket = BUCKET_IGNORE
        rejection_reason = "Editorial score below the threshold for a recommendation."

    # A high score that misses a Strong floor (weak research match or a peripheral theme) is a
    # Worth-Considering at most — never a must-publish. This is what stops fresh, high-trust but
    # weakly-connected stories (Bengaluru rent rant → metro paper, Air-India dope test →
    # airline-industry brief) from being presented as Strong Recommendations.
    if bucket == BUCKET_IGNORE and rejection_reason and rejection_reason.startswith("Editorial score") \
            and score >= 0.44 and strong_evidence:
        bucket, rejection_reason = BUCKET_CONSIDER, None
    if bucket == BUCKET_STRONG and not (strong_research and strong_mission):
        bucket = BUCKET_CONSIDER

    # Political rhetoric / reaction ("X calls for", "row over", personal rants) is never a
    # must-publish, whatever its wording overlap with an abstract-noun publication. It is capped
    # at Worth Considering, and only survives at all with a genuinely strong research match.
    rhetoric_capped = False
    if rhetoric and bucket == BUCKET_STRONG:
        bucket = BUCKET_CONSIDER
        rhetoric_capped = True
    if rhetoric and not strong_research and bucket in (BUCKET_CONSIDER, BUCKET_MONITOR):
        bucket = BUCKET_IGNORE
        rejection_reason = (
            "Political reaction/rhetoric with no strong, specific research match — wording "
            "overlap with a publication is not a genuine editorial connection."
        )

    # Clickbait and pure human-interest framing never carry a "must publish" recommendation,
    # even with a policy angle — they are, at best, worth considering.
    if bucket == BUCKET_STRONG and (is_clickbait(headline) or category == "human_interest"):
        bucket = BUCKET_CONSIDER

    # Subject-overlap gate (Pranay's "fewer, stronger" ask): a Strong Recommendation must be
    # backed by a document about the *same subject*, not a same-theme neighbour that cleared
    # the evidence gate on a semantic score alone. Without concrete subject overlap the item is
    # downgraded to Worth Considering — kept in the plan, but not presented as a must-publish
    # with high confidence. This removes the forced "Strong" matches seen in W32/W33.
    downgraded_weak_subject = False
    if bucket == BUCKET_STRONG and evidence_docs and not subject_overlap:
        bucket = BUCKET_CONSIDER
        downgraded_weak_subject = True

    # Minimum-evidence gate (Pranay's rule): a recommendation must rest on Takshashila's own
    # research. Without a topically-relevant publication or op-ed — i.e. only LinkedIn posts,
    # calendar events, or loose semantic neighbours matched — the story is not recommended.
    if not has_publication_evidence and bucket in (BUCKET_STRONG, BUCKET_CONSIDER, BUCKET_MONITOR):
        bucket = BUCKET_IGNORE
        rejection_reason = (
            "No topically-relevant Takshashila publication or op-ed supports this — only "
            "LinkedIn/calendar or loose matches were found. The pipeline does not recommend "
            "content without an internal research base."
        )

    confidence = "High" if score >= 0.62 and strong_evidence else ("Medium" if score >= 0.44 else "Low")
    # High confidence is reserved for Strong Recommendations. If the item was capped or
    # downgraded below Strong (weak subject, peripheral mission, rhetoric, clickbait), it is at
    # most Medium confidence — the label must not contradict the bucket.
    if bucket != BUCKET_STRONG and confidence == "High":
        confidence = "Medium"
    # Mission area is grounded in the *cited research*, not the raw news theme (which the news
    # classifier sometimes gets wrong — an Air-India story tagged "United States", a Vande Mataram
    # row tagged "Health & Biosecurity"). Prefer a theme shared by both the article and the
    # supporting documents; fall back to the article's own themes only if there is no overlap.
    doc_themes: List[str] = []
    for doc in evidence_docs:
        doc_themes.extend(_doc_field(doc, "themes") or [])
    shared_themes = [t for t in themes if t in set(doc_themes)]
    mission_pool = shared_themes or (doc_themes if doc_themes else themes)
    mission_area = max(mission_pool, key=mission_theme_priority) if mission_pool else None
    if research_docs is not None:
        suggested_expert, expert_reason = infer_expert_with_reason(evidence_docs, themes, mission_area)
    else:
        suggested_expert, expert_reason = infer_author(themes), None

    # The title cited in the rationale must be the same one the planner shows as the "best
    # supporting publication" — a real publication, never a junk auto-title like "Microsoft
    # Word - …". Skipping junk here keeps "Why this is scheduled" and "Best supporting
    # publication" consistent (they diverged in W33).
    top_title = None
    for doc in evidence_docs:
        candidate = _doc_field(doc, "title")
        if candidate and not is_junk_title(candidate):
            top_title = candidate
            break
    if top_title is None:  # fall back to any title only if every candidate was junk
        for doc in evidence_docs:
            if _doc_field(doc, "title"):
                top_title = _doc_field(doc, "title")
                break
    why_now = _why_now(article, current_importance)
    why_takshashila = _why_takshashila(themes, top_title, best_doc, strong_evidence)

    # --- v17: explainable confidence, editorial angle, priority, marketing brief ----------
    breakdown, overall_confidence = _confidence_breakdown(positives, has_publication_evidence, best_doc)
    editorial_angle = _editorial_angle(headline, mission_area, shared_terms)
    editorial_priority = _editorial_priority(bucket, current_importance) if bucket in (BUCKET_STRONG, BUCKET_CONSIDER, BUCKET_MONITOR) else None

    # The evidence titles the marketer should cite, cleaned of junk auto-titles.
    cite_titles = dedupe_preserve_order(
        [str(_doc_field(d, "title")) for d in evidence_docs if _doc_field(d, "title") and not is_junk_title(_doc_field(d, "title"))]
    )[:3]
    marketing_brief = {
        "editorial_hook": _editorial_hook(headline, mission_area, top_title),
        "evidence_to_cite": cite_titles,
        "recommended_format": None,   # filled by the planner (it owns format choice + diversity)
        "target_audience": _AUDIENCE_BY_MISSION.get(mission_area or "", "Policymakers, researchers and media"),
        "why_now": why_now,
    } if bucket in (BUCKET_STRONG, BUCKET_CONSIDER, BUCKET_MONITOR) else {}

    return EditorialAssessment(
        article_id=article.get("id", ""),
        headline=headline,
        bucket=bucket,
        score=round(score, 3),
        components={k: round(v, 3) for k, v in positives.items()},
        penalties=penalties,
        rejection_reason=rejection_reason,
        confidence=confidence,
        category=category,
        mission_area=mission_area,
        suggested_expert=suggested_expert,
        why_now=why_now,
        why_takshashila=why_takshashila,
        keywords=dedupe_preserve_order(themes)[:8],
        confidence_breakdown=breakdown,
        overall_confidence=overall_confidence,
        editorial_angle=editorial_angle,
        editorial_priority=editorial_priority,
        expert_reason=expert_reason,
        marketing_brief=marketing_brief,
    )


def _editorial_hook(headline: str, mission_area: Optional[str], top_title: Optional[str]) -> str:
    """The one-sentence insight Takshashila should emphasise — the spine of the piece."""
    lens = _ANGLE_LENS.get(mission_area or "", "what it means for Indian public policy")
    if top_title and not is_junk_title(top_title):
        return f"Takshashila's work on {str(top_title)[:70]} lets us explain {lens}, rather than react to the news."
    return f"Lead with {lens}, grounded in Takshashila's own research."


def infer_expert_with_reason(
    docs: Sequence[Dict[str, Any]], themes: Sequence[str], mission_area: Optional[str]
) -> Tuple[str, Optional[str]]:
    """Pick the expert AND say why: prefer the author of the cited research, with a reason that
    names the basis (authored the closest publication / owns the theme)."""
    tally: Dict[str, int] = {}
    for doc in docs:
        author = _clean_author(_doc_field(doc, "author") if not isinstance(doc, dict) else doc.get("author"))
        if not author:
            continue
        for single in re.split(r"[,;]", author):
            single = single.strip()
            if _clean_author(single):
                tally[single] = tally.get(single, 0) + 1
    if tally:
        expert = max(tally.items(), key=lambda kv: kv[1])[0]
        return expert, "Authored or co-authored the cited Takshashila research."
    # No author is recorded on the cited research. Per Pranay's review, do NOT fall back to a
    # theme-owner — assigning the same person to every Governance/Defence/China story is worse
    # than leaving it open. "Unassigned" is the honest answer.
    return "Unassigned — no author recorded on the cited research", None


def _why_now(article: Dict[str, Any], recency: float) -> str:
    published = article.get("published_at")
    source = article.get("source") or "the press"
    if recency >= 0.8:
        return f"Breaking this week in {source}; interest is live and a timely explainer will land while attention holds."
    if recency >= 0.6:
        return f"Reported recently in {source}; still current enough for a considered response."
    return f"Reported in {source}; of continuing rather than breaking interest."


def _why_takshashila(themes: Sequence[str], top_title: Optional[str], best_doc: float, strong: bool) -> str:
    theme_str = ", ".join(themes[:2]) if themes else "the institution's agenda"
    if strong and top_title:
        return (
            f"Sits squarely in {theme_str}, and Takshashila has directly relevant published work "
            f"(closest: \u201c{str(top_title)[:70]}\u201d) to cite rather than argue from scratch."
        )
    if top_title:
        return f"Related to {theme_str}; the closest internal work is \u201c{str(top_title)[:70]}\u201d, usable as background."
    return f"Touches {theme_str}, but the internal basis is thin — treat as background."


# --------------------------------------------------------------------------- #
# Duplicate clustering                                                         #
# --------------------------------------------------------------------------- #

_DUP_STOP = {
    "the", "a", "an", "of", "in", "on", "for", "to", "and", "is", "as", "at", "by", "with",
    "amid", "after", "over", "live", "update", "updates", "day", "says", "said", "how", "why",
    "what", "new", "india", "indian",
}


def _signature(headline: str) -> set:
    return {t for t in tokenise(headline or "") if len(t) > 2 and t not in _DUP_STOP}


def _prefix_key(headline: str) -> str:
    """The first few significant tokens — a robust key for 'same story, different day'
    headlines like "Kerala rains: …" or "Parliament monsoon session: …"."""
    sig = [t for t in tokenise(headline or "") if len(t) > 2 and t not in _DUP_STOP]
    return " ".join(sig[:2])


def _distinctive(headline: str) -> set:
    """Longer, content-bearing tokens that identify a specific event (place, actor, object)."""
    return {t for t in tokenise(headline or "") if len(t) >= 5 and t not in _DUP_STOP}


def cluster_candidates(articles: Sequence[Dict[str, Any]], threshold: float = 0.5) -> List[List[Dict[str, Any]]]:
    """Group articles that cover the same event so it is recommended once, with supporting
    sources. Two articles cluster when their headline keyword sets overlap enough (Jaccard),
    share the same leading topic phrase, or share two or more distinctive tokens — the last
    catches rolling coverage of one event across days under different headlines and outlets
    (e.g. the same vessel attack reported three different ways)."""
    clusters: List[List[Dict[str, Any]]] = []
    signatures: List[set] = []
    prefixes: List[str] = []
    distincts: List[set] = []
    for article in articles:
        sig = _signature(article.get("headline", ""))
        prefix = _prefix_key(article.get("headline", ""))
        dist = _distinctive(article.get("headline", ""))
        placed = False
        for index, existing in enumerate(signatures):
            same_prefix = bool(prefix) and prefix == prefixes[index]
            overlap = jaccard(list(existing), list(sig)) if (existing and sig) else 0.0
            shared_dist = len(dist & distincts[index])
            if same_prefix or overlap >= threshold or shared_dist >= 2:
                clusters[index].append(article)
                signatures[index] = existing | sig
                distincts[index] = distincts[index] | dist
                placed = True
                break
        if not placed:
            clusters.append([article])
            signatures.append(sig)
            prefixes.append(prefix)
            distincts.append(dist)
    return clusters


# Effort heuristic used by the planner to label each brief.
def estimate_effort(bucket: str, related_docs: Sequence[Any]) -> str:
    if bucket == BUCKET_STRONG and len(related_docs) >= 2:
        return "Low — strong existing material to build on"
    if bucket in (BUCKET_STRONG, BUCKET_CONSIDER):
        return "Medium — some drafting from existing work"
    return "High — limited internal material"
