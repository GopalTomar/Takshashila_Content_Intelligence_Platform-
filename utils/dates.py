"""Date parsing and formatting helpers (Indian Standard Time by default)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - python < 3.9
    ZoneInfo = None  # type: ignore

from config.settings import settings

_FORMATS = (
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%d %B %Y",
    "%B %d, %Y",
    "%a, %d %b %Y %H:%M:%S %z",
    "%a, %d %b %Y %H:%M:%S %Z",
)


def local_tz():
    if ZoneInfo is not None:
        try:
            return ZoneInfo(settings.timezone)
        except Exception:
            return timezone(timedelta(hours=5, minutes=30))
    return timezone(timedelta(hours=5, minutes=30))


def now_local() -> datetime:
    return datetime.now(tz=local_tz())


def parse_datetime(value: object) -> Optional[datetime]:
    """Parse the many shapes of date we receive from Google, LinkedIn and RSS."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=local_tz())
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=local_tz())
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+0000"
    normalised = text.replace("+05:30", "+0530").replace("+00:00", "+0000")
    for fmt in _FORMATS:
        try:
            parsed = datetime.strptime(normalised, fmt)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=local_tz())
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=local_tz())
    except ValueError:
        return None


def to_iso(value: object) -> Optional[str]:
    parsed = parse_datetime(value)
    return parsed.isoformat() if parsed else None


def iso_week(value: object) -> Optional[str]:
    parsed = parse_datetime(value)
    if not parsed:
        return None
    year, week, _ = parsed.isocalendar()
    return f"{year}-W{week:02d}"


def week_bounds(reference: Optional[datetime] = None) -> tuple[datetime, datetime]:
    ref = reference or now_local()
    monday = (ref - timedelta(days=ref.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday, monday + timedelta(days=7)


def day_name(value: object) -> Optional[str]:
    parsed = parse_datetime(value)
    return parsed.strftime("%A") if parsed else None


def humanise(value: object, fmt: str = "%d %b %Y, %H:%M") -> str:
    parsed = parse_datetime(value)
    return parsed.strftime(fmt) if parsed else "—"


def daterange(start: datetime, end: datetime) -> Iterable[date]:
    current = start.date()
    while current < end.date():
        yield current
        current += timedelta(days=1)
