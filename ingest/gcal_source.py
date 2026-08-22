"""Google Calendar as a first-class knowledge source, via a service account.

This fetches events from the Google Calendar API using service-account credentials (no
OAuth, no browser, no token cache), normalises the raw API records into the platform's
`events` shape, and feeds them through the *existing* calendar ingestion path — the same
normaliser, the same `events` table, the same `_mirror_event_document` that turns each event
into a knowledge-base document, the same embedding/index/retrieval pipeline. No separate
vector store, no parallel schema.

Everything is configuration-driven (calendar id, credential path, scopes, look-back/forward
windows, page size, limits) and the sync is incremental: a per-calendar sync token is stored
so each run only pulls new, changed and cancelled events. The googleapiclient/google-auth
libraries are imported lazily so importing this module never breaks an install that has not
enabled the calendar feature.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config.settings import settings
from database import db
from ingest.calendar_ingest import _mirror_event_document, normalise_event
from utils.dates import now_local
from utils.logging_utils import get_logger

log = get_logger(__name__)

STATE_SYNC_TOKEN = "gcal_sync_token"
STATE_LAST_SYNC = "last_gcal_sync"


class CalendarAuthError(RuntimeError):
    """Raised when service-account credentials cannot be loaded or are rejected."""


class CalendarUnavailable(RuntimeError):
    """Raised when the Google client libraries are not installed."""


def _require_libraries():
    try:
        from google.oauth2 import service_account  # noqa: F401
        from googleapiclient.discovery import build  # noqa: F401
    except ImportError as exc:  # pragma: no cover - depends on optional deps
        raise CalendarUnavailable(
            "google-api-python-client and google-auth are required for calendar sync. "
            "Install them with: pip install google-api-python-client google-auth"
        ) from exc


def _credentials_path() -> Path:
    """Resolve the service-account key path from configuration.

    A relative path is looked up first as given, then under the data directory, so operators
    can drop the key in data/ without an absolute path. Never hardcoded.
    """
    raw = settings.gcal_credentials_file
    candidate = Path(raw)
    if candidate.is_absolute() and candidate.exists():
        return candidate
    for base in (Path.cwd(), settings.data_dir, settings.data_dir.parent):
        option = base / raw
        if option.exists():
            return option
    return candidate  # return as-is; caller raises a clear error if missing


def build_service():
    """Build an authenticated Calendar API client from the service account key."""
    _require_libraries()
    from google.auth.exceptions import GoogleAuthError
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    path = _credentials_path()
    if not path.exists():
        raise CalendarAuthError(
            f"Service account key not found at '{path}'. Set GCAL_CREDENTIALS_FILE to its location."
        )
    try:
        creds = service_account.Credentials.from_service_account_file(
            str(path), scopes=list(settings.gcal_scopes)
        )
        return build("calendar", "v3", credentials=creds, cache_discovery=False)
    except (ValueError, GoogleAuthError) as exc:
        raise CalendarAuthError(f"Failed to load service account credentials: {exc}") from exc


# --------------------------------------------------------------------------- #
# Normalisation: raw Google API event -> the shape normalise_event() expects   #
# --------------------------------------------------------------------------- #
def _flatten_api_event(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Map a raw Calendar API event onto the flat keys the existing normaliser consumes.

    The API nests start/end (`start.dateTime` | `start.date`) and organiser (`organizer.email`),
    which the file-based normaliser does not expect. This adapter flattens them so the same
    `normalise_event` handles API and file exports identically — one normalisation path.
    """
    def _when(block: Dict[str, Any]) -> Optional[str]:
        if not isinstance(block, dict):
            return None
        return block.get("dateTime") or block.get("date")

    start_block = raw.get("start", {}) or {}
    end_block = raw.get("end", {}) or {}
    organizer = raw.get("organizer", {}) or {}
    creator = raw.get("creator", {}) or {}

    attendees = [
        att.get("displayName") or att.get("email")
        for att in (raw.get("attendees") or [])
        if isinstance(att, dict) and (att.get("displayName") or att.get("email"))
    ]

    # Conference / meeting links from the structured field or the location.
    meeting_link = None
    conference = raw.get("conferenceData", {}) or {}
    for entry in conference.get("entryPoints", []) or []:
        if entry.get("uri"):
            meeting_link = entry["uri"]
            break

    all_day = "date" in start_block and "dateTime" not in start_block
    recurring = bool(raw.get("recurringEventId")) or bool(raw.get("recurrence"))

    return {
        "id": raw.get("id"),
        "uid": raw.get("iCalUID") or raw.get("id"),
        "title": raw.get("summary") or "",
        "description": raw.get("description") or "",
        "location": raw.get("location") or (meeting_link or ""),
        "start": _when(start_block),
        "end": _when(end_block),
        "all_day": all_day,
        "status": raw.get("status"),
        "organizer": organizer.get("displayName") or organizer.get("email") or creator.get("email"),
        "attendees": attendees,
        "recurring": recurring,
        # Carry through some API-only fields for the document metadata.
        "html_link": raw.get("htmlLink"),
        "meeting_link": meeting_link,
        "visibility": raw.get("visibility"),
        "created": raw.get("created"),
        "updated": raw.get("updated"),
    }


# --------------------------------------------------------------------------- #
# Fetch                                                                        #
# --------------------------------------------------------------------------- #
def _fetch_page(service, calendar_id: str, page_token: Optional[str], sync_token: Optional[str],
                time_min: Optional[str], time_max: Optional[str]) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "calendarId": calendar_id,
        "singleEvents": True,
        "maxResults": settings.gcal_page_size,
        "pageToken": page_token,
    }
    if sync_token:
        # Incremental: a sync token supersedes time windows and ordering.
        params["syncToken"] = sync_token
    else:
        params["orderBy"] = "startTime"
        if time_min:
            params["timeMin"] = time_min
        if time_max:
            params["timeMax"] = time_max
    return service.events().list(**params).execute()


def _window() -> Tuple[str, str]:
    now = datetime.now(timezone.utc)
    time_min = (now - timedelta(days=settings.gcal_lookback_days)).isoformat()
    time_max = (now + timedelta(days=settings.gcal_future_days)).isoformat()
    return time_min, time_max


def sync_calendar(calendar_id: Optional[str] = None, force_full: bool = False) -> Dict[str, Any]:
    """Synchronise the configured calendar into the knowledge base.

    Incremental by default: only new, updated and cancelled events since the last run are
    processed, using a stored sync token. A full sync is used on the first run, when forced,
    or when Google invalidates the token (HTTP 410), in which case we transparently fall back
    to a windowed full sync.
    """
    calendar_id = calendar_id or settings.gcal_calendar_id
    if not calendar_id:
        return {"status": "not_configured", "message": "GCAL_CALENDAR_ID is not set.", "ingested": 0}

    started = now_local().isoformat()
    report = {
        "status": "ok",
        "calendar_id": calendar_id,
        "new_or_updated": 0,
        "deleted": 0,
        "skipped": 0,
        "pages": 0,
        "mode": "full" if force_full else "incremental",
    }

    try:
        service = build_service()
    except (CalendarUnavailable, CalendarAuthError) as exc:
        log.warning("Calendar sync unavailable: %s", exc)
        db.record_job("gcal_sync", "error", str(exc), started_at=started)
        return {"status": "error", "message": str(exc), "ingested": 0}

    from googleapiclient.errors import HttpError

    sync_token = None if force_full else db.get_state(STATE_SYNC_TOKEN)
    time_min, time_max = _window()
    page_token: Optional[str] = None
    next_sync_token: Optional[str] = None
    processed_ids: set = set()

    log.info("Calendar sync started (calendar=%s, mode=%s)", calendar_id, report["mode"])
    while True:
        try:
            result = _fetch_page(service, calendar_id, page_token, sync_token, time_min, time_max)
        except HttpError as exc:
            status = getattr(exc, "resp", None).status if getattr(exc, "resp", None) else None
            if status == 410:
                # Sync token expired — Google asks for a fresh full sync.
                log.warning("Calendar sync token expired; falling back to a full sync")
                db.set_state(STATE_SYNC_TOKEN, "")
                return sync_calendar(calendar_id=calendar_id, force_full=True)
            if status == 404:
                message = f"Calendar '{calendar_id}' not found."
            elif status == 403:
                message = f"Permission denied for '{calendar_id}'. Share it with the service account email."
            elif status == 401:
                message = "Invalid or revoked service-account credentials (401)."
            else:
                message = f"Calendar API error: {exc}"
            log.error(message)
            db.record_job("gcal_sync", "error", message, started_at=started)
            return {"status": "error", "message": message, **report}

        report["pages"] += 1
        for raw in result.get("items", []):
            event_id = raw.get("id")
            if not event_id or event_id in processed_ids:
                continue
            processed_ids.add(event_id)

            # Cancelled events are removed from the knowledge base.
            if raw.get("status") == "cancelled":
                db.execute("DELETE FROM events WHERE id = ?", (event_id,))
                db.execute("DELETE FROM documents WHERE uuid = ?", (f"event::{event_id}",))
                report["deleted"] += 1
                continue

            flat = _flatten_api_event(raw)
            row = normalise_event(flat, source_file=f"gcal:{calendar_id}")
            if not row.get("title"):
                report["skipped"] += 1
                continue
            # Enrich with API-only fields the file normaliser does not carry.
            if flat.get("meeting_link") and not row.get("meeting_link"):
                row["meeting_link"] = flat["meeting_link"]
            db.upsert("events", row, conflict_key="id")
            _mirror_event_document(row)
            report["new_or_updated"] += 1

            if len(processed_ids) >= settings.gcal_max_events:
                log.warning("Reached GCAL_MAX_EVENTS (%s); stopping", settings.gcal_max_events)
                break

        next_sync_token = result.get("nextSyncToken") or next_sync_token
        page_token = result.get("nextPageToken")
        if not page_token or len(processed_ids) >= settings.gcal_max_events:
            break

    if next_sync_token:
        db.set_state(STATE_SYNC_TOKEN, next_sync_token)
    db.set_state(STATE_LAST_SYNC, now_local().isoformat())
    detail = (
        f"{report['new_or_updated']} new/updated, {report['deleted']} deleted, "
        f"{report['skipped']} skipped across {report['pages']} page(s)"
    )
    db.record_job("gcal_sync", "success", detail, started_at=started)
    log.info("Calendar sync complete: %s", detail)
    report["ingested"] = report["new_or_updated"]
    return report


def calendar_status() -> Dict[str, Any]:
    """A snapshot for the dashboard: configuration, last sync, counts, recent errors."""
    events_indexed = int(db.scalar("SELECT COUNT(*) FROM documents WHERE source_type = 'calendar'") or 0)
    total_events = int(db.scalar("SELECT COUNT(*) FROM events") or 0)
    upcoming = int(
        db.scalar("SELECT COUNT(*) FROM events WHERE start_at >= ?", (now_local().isoformat(),)) or 0
    )
    last_error = db.query_one(
        "SELECT detail, started_at FROM job_runs WHERE job_name = 'gcal_sync' AND status = 'error' ORDER BY started_at DESC LIMIT 1"
    )
    return {
        "enabled": settings.gcal_enabled,
        "configured": bool(settings.gcal_calendar_id),
        "calendar_id": settings.gcal_calendar_id or "(not set)",
        "credentials_present": _credentials_path().exists(),
        "last_sync": db.get_state(STATE_LAST_SYNC),
        "has_sync_token": bool(db.get_state(STATE_SYNC_TOKEN)),
        "total_events": total_events,
        "events_indexed": events_indexed,
        "upcoming_events": upcoming,
        "last_error": dict(last_error) if last_error else None,
    }
