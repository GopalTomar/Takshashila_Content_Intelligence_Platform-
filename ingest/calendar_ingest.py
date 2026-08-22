"""Google Calendar ingestion.

The export ships in four shapes (ICS, CSV, JSONL, Markdown). JSONL preserves the most
metadata — full description, attendee array, UID, recurrence flag — so it is the default.
CSV and ICS are supported as fallbacks; Markdown is treated as a read-only rendering.
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from config.settings import settings
from database import db
from utils.dates import now_local, parse_datetime, iso_week
from utils.logging_utils import get_logger
from utils.text import (
    clean_html,
    weighted_themes,
    dedupe_preserve_order,
    extract_urls,
    summarise,
)

log = get_logger(__name__)

MEET_RE = re.compile(r"https?://(?:meet\.google\.com|[\w.-]*zoom\.us|teams\.microsoft\.com)/[^\s<>\"')]+")
# The trigger phrase is matched case-insensitively; the name itself is not, because
# re.IGNORECASE would let [A-Z] match lower-case words and swallow the rest of the sentence.
SPEAKER_RE = re.compile(
    r"(?i:led by|presented by|speakers?\s*[:\-]|in conversation with|chaired by|hosted by)\s+"
    r"((?:[A-Z][\w.'\-]+\s+){1,3}[A-Z][\w.'\-]+)"
)
CHAIR_RE = re.compile(r"(?:Chair|Secretary)\s*[-:]\s*([A-Z][\w.'-]+(?:\s+[A-Z][\w.'-]+){0,3})")

EVENT_TYPE_RULES: List[tuple[str, List[str]]] = [
    ("Podcast", ["podcast", "attention span", "all things policy", "recording"]),
    ("Course", ["ecc", "gcpp", "pgp", "cohort", "class", "module", "lecture", "masterclass", "course"]),
    ("Workshop", ["workshop", "training", "bootcamp", "hands-on", "simulation"]),
    ("Public Event", ["expert dialogue", "seminar", "webinar", "panel", "conference", "book launch", "public", "dialogue", "roundtable", "summit"]),
    ("Research Meeting", ["research", "review meeting", "paper", "manuscript", "editorial", "brainstorm"]),
    ("Internal", ["staff", "mandatory", "team", "standup", "stand-up", "all hands", "internal", "meeting", "1:1", "catch up", "sync"]),
]

PROGRAMME_RULES: List[tuple[str, List[str]]] = [
    ("Geospatial Programme", ["geospatial", "gis", "remote sensing", "geoai", "cartograph"]),
    ("Advanced Biology Programme", ["biology", "biosecurity", "biotech", "health", "pandemic"]),
    ("High-Tech Geopolitics", ["semiconductor", "chip", "high-tech", "technology geopolitics", "export control"]),
    ("Indo-Pacific Studies", ["indo-pacific", "quad", "maritime", "asean", "west asia", "china", "taiwan"]),
    ("Strategic Studies", ["defence", "military", "nuclear", "security", "war", "deterrence"]),
    ("Technology & Policy Programme", ["ai ", "artificial intelligence", "data", "digital", "cyber", "internet", "spectrum"]),
    ("Economic Policy", ["economy", "economic", "trade", "fiscal", "industrial policy", "budget"]),
    ("GCPP", ["gcpp", "graduate certificate"]),
    ("PGP", ["pgp", "post graduate programme", "postgraduate programme"]),
    ("ECC", ["ecc", "executive certificate"]),
]

INTERNAL_MARKERS = ["staff", "mandatory", "internal", "team meeting", "stand-up", "standup", "all hands", "1:1", "review meeting"]


def _score_rules(
    title: str,
    description: str,
    rules: Iterable[tuple[str, List[str]]],
    title_weight: int = 4,
    min_score: int = 1,
) -> Optional[str]:
    """Score every rule with the title weighted above the description body.

    Calendar descriptions frequently contain reading lists and boilerplate that mention
    unrelated formats ("Podcast", "Report"), so title evidence must dominate.
    """
    best_label, best_score = None, 0
    for label, triggers in rules:
        score = 0
        for trigger in triggers:
            pattern = re.compile(r"\b" + re.escape(trigger.strip()) + r"\b", re.IGNORECASE)
            score += len(pattern.findall(title or "")) * title_weight
            score += len(pattern.findall(description or ""))
        if score > best_score:
            best_label, best_score = label, score
    return best_label if best_score >= min_score else None


def classify_event_type(title: str, description: str) -> str:
    return _score_rules(title, description, EVENT_TYPE_RULES) or "Other"


def detect_programme(title: str, description: str) -> Optional[str]:
    """Assign a programme only on title evidence, or on repeated body evidence.

    A single passing mention in a reading list is not enough to claim ownership.
    """
    return _score_rules(title, description, PROGRAMME_RULES, min_score=4)


def detect_audience(title: str, description: str, attendees: List[str]) -> str:
    blob = f"{title} {description}".lower()
    if any(marker in blob for marker in INTERNAL_MARKERS):
        return "Internal"
    external = [a for a in attendees if a and "takshashila.org.in" not in a and "resource.calendar.google.com" not in a]
    return "External" if external else "Internal"


NAME_TOKEN_RE = re.compile(r"^[A-Z][a-z'\-]{1,20}\.?$")
NAME_STOPWORDS = {
    "the", "these", "this", "that", "law", "report", "session", "meeting", "google", "meet",
    "chair", "secretary", "join", "reading", "list", "articles", "media", "full", "policy",
}


def _looks_like_person(name: str) -> bool:
    tokens = [t for t in name.split() if t]
    if not (2 <= len(tokens) <= 4):
        return False
    if any(token.lower() in NAME_STOPWORDS for token in tokens):
        return False
    return all(NAME_TOKEN_RE.match(token) for token in tokens)


def extract_speakers(description: str, attendees: List[str]) -> List[str]:
    """Named people mentioned as speakers, plus non-Takshashila attendees.

    Both are heuristics: the first is a phrase-pattern match on the description, the second
    infers a name from the local part of an external email address. Treat as indicative.
    """
    found: List[str] = []
    for pattern in (SPEAKER_RE, CHAIR_RE):
        for match in pattern.findall(description or ""):
            name = re.sub(r"\s+", " ", str(match)).strip(" .,")
            if _looks_like_person(name):
                found.append(name)
    externals = []
    for address in attendees:
        if not address or "@" not in address:
            continue
        domain = address.split("@")[1].lower()
        if "takshashila.org.in" in domain or "calendar.google.com" in domain:
            continue
        local = re.sub(r"[0-9_]+", " ", address.split("@")[0]).replace(".", " ").strip()
        candidate = " ".join(part.capitalize() for part in local.split() if part)
        if _looks_like_person(candidate):
            externals.append(candidate)
    return dedupe_preserve_order(found + externals)[:8]


def _duration_minutes(start: Any, end: Any) -> Optional[int]:
    start_dt, end_dt = parse_datetime(start), parse_datetime(end)
    if not start_dt or not end_dt:
        return None
    return max(0, int((end_dt - start_dt).total_seconds() // 60))


def normalise_event(raw: Dict[str, Any], source_file: str) -> Dict[str, Any]:
    """Turn one raw calendar record into the `events` table shape."""
    title = (raw.get("title") or raw.get("summary") or "").strip()
    description_raw = raw.get("description") or ""
    description = clean_html(description_raw)

    attendees = raw.get("attendees") or []
    if isinstance(attendees, str):
        attendees = [a.strip() for a in re.split(r"[;,]", attendees) if a.strip()]

    categories = raw.get("categories") or []
    if isinstance(categories, str):
        categories = [c.strip() for c in re.split(r"[;,]", categories) if c.strip()]

    all_day = raw.get("all_day")
    if isinstance(all_day, str):
        all_day = all_day.strip().lower() in {"true", "1", "yes"}
    recurring = raw.get("recurring")
    if isinstance(recurring, str):
        recurring = recurring.strip().lower() in {"true", "1", "yes"}

    meet_links = MEET_RE.findall(description_raw) or MEET_RE.findall(description)

    return {
        "id": raw.get("id") or raw.get("uid") or db.dumps(title)[:32],
        "uid": raw.get("uid"),
        "title": title,
        "description": description,
        "location": (raw.get("location") or "").strip(),
        "start_at": parse_datetime(raw.get("start")).isoformat() if parse_datetime(raw.get("start")) else None,
        "end_at": parse_datetime(raw.get("end")).isoformat() if parse_datetime(raw.get("end")) else None,
        "all_day": 1 if all_day else 0,
        "status": raw.get("status"),
        "organizer": raw.get("organizer"),
        "attendees": db.dumps(attendees),
        "attendee_count": len(attendees),
        "categories": db.dumps(categories),
        "recurring": 1 if recurring else 0,
        "week": raw.get("week") or iso_week(raw.get("start")),
        "duration_min": _duration_minutes(raw.get("start"), raw.get("end")),
        "event_type": classify_event_type(title, description),
        "audience": detect_audience(title, description, attendees),
        "programme": detect_programme(title, description),
        "speakers": db.dumps(extract_speakers(description, attendees)),
        "meeting_link": meet_links[0] if meet_links else None,
        "themes": db.dumps(weighted_themes(title, description)),
        "source_file": source_file,
        "ingested_at": now_local().isoformat(),
    }


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                log.warning("Skipping malformed JSONL line %s in %s: %s", line_no, path.name, exc)
    return records


def read_csv(path: Path) -> List[Dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def read_ics(path: Path) -> List[Dict[str, Any]]:
    """Minimal ICS reader — no external dependency, handles folded lines."""
    text = path.read_text(encoding="utf-8", errors="ignore")
    text = re.sub(r"\r?\n[ \t]", "", text)  # unfold
    events: List[Dict[str, Any]] = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, flags=re.DOTALL):
        record: Dict[str, Any] = {"attendees": [], "categories": []}
        for line in block.strip().splitlines():
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            name = key.split(";")[0].upper()
            value = value.replace("\\n", "\n").replace("\\,", ",")
            if name == "UID":
                record["uid"] = value
                record.setdefault("id", value)
            elif name == "SUMMARY":
                record["title"] = value
            elif name == "DESCRIPTION":
                record["description"] = value
            elif name == "LOCATION":
                record["location"] = value
            elif name == "DTSTART":
                record["start"] = value
                record["all_day"] = "T" not in value
            elif name == "DTEND":
                record["end"] = value
            elif name == "STATUS":
                record["status"] = value
            elif name == "ORGANIZER":
                record["organizer"] = value.replace("mailto:", "")
            elif name == "ATTENDEE":
                record["attendees"].append(value.replace("mailto:", ""))
            elif name == "CATEGORIES":
                record["categories"].extend([c.strip() for c in value.split(",") if c.strip()])
            elif name == "RRULE":
                record["recurring"] = True
        if record.get("title"):
            events.append(record)
    return events


def load_calendar_file(path: Path) -> List[Dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".jsonl":
        return read_jsonl(path)
    if suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, list) else payload.get("events", [])
    if suffix == ".csv":
        return read_csv(path)
    if suffix == ".ics":
        return read_ics(path)
    raise ValueError(f"Unsupported calendar export format: {path.suffix}")


def ingest_events(paths: Optional[List[Path]] = None) -> Dict[str, Any]:
    """Ingest calendar exports into `events` and mirror them into `documents`."""
    db.init_db()
    if paths is None:
        candidates = ["events.jsonl", "events.json", "events.ics", "events.csv"]
        paths = []
        for name in candidates:
            candidate = settings.raw_dir / name
            if candidate.exists():
                paths = [candidate]
                break
    if not paths:
        return {"status": "no_input", "ingested": 0, "message": "No calendar export found in data/raw."}

    total = 0
    for path in paths:
        raw_records = load_calendar_file(Path(path))
        log.info("Calendar: %s records read from %s", len(raw_records), path)
        for raw in raw_records:
            # A record straight from the Google Calendar API nests start/end and organiser;
            # flatten it first so the same normaliser handles API dumps and flat exports alike.
            if isinstance(raw.get("start"), dict) or raw.get("kind") == "calendar#event":
                from ingest.gcal_source import _flatten_api_event

                if raw.get("status") == "cancelled":
                    continue
                raw = _flatten_api_event(raw)
            row = normalise_event(raw, source_file=Path(path).name)
            if not row["title"]:
                continue
            db.upsert("events", row, conflict_key="id")
            _mirror_event_document(row)
            total += 1

    db.set_state("last_calendar_ingest", now_local().isoformat())
    db.record_job("calendar_ingest", "success", f"{total} events from {[Path(p).name for p in paths]}")
    return {"status": "ok", "ingested": total, "files": [Path(p).name for p in paths]}


def _mirror_event_document(row: Dict[str, Any]) -> None:
    """Calendar events are first-class knowledge-base documents so RAG can cite them."""
    body_parts = [row["title"], row.get("description") or ""]
    if row.get("location"):
        body_parts.append(f"Location: {row['location']}")
    speakers = db.loads(row.get("speakers"), [])
    if speakers:
        body_parts.append("Speakers: " + ", ".join(speakers))
    body = "\n\n".join(part for part in body_parts if part)

    document = {
        "uuid": f"event::{row['id']}",
        "source_type": "calendar",
        "source_id": row["id"],
        "url": row.get("meeting_link"),
        "title": row["title"],
        "summary": summarise(row.get("description") or row["title"]),
        "body": body,
        "author": row.get("organizer"),
        "programme": row.get("programme"),
        "department": row.get("event_type"),
        "themes": row.get("themes"),
        "keywords": db.dumps(extract_urls(row.get("description") or "")[:5]),
        "entities": db.dumps({"speakers": speakers}),
        "created_at": row.get("start_at"),
        "modified_at": row.get("end_at"),
        "ingested_at": now_local().isoformat(),
        "content_hash": None,
        "metadata": db.dumps(
            {
                "event_type": row.get("event_type"),
                "audience": row.get("audience"),
                "week": row.get("week"),
                "duration_min": row.get("duration_min"),
                "attendee_count": row.get("attendee_count"),
                "all_day": bool(row.get("all_day")),
                "start_at": row.get("start_at"),
            }
        ),
    }
    db.upsert("documents", document, conflict_key="uuid")


if __name__ == "__main__":  # pragma: no cover
    print(ingest_events())
