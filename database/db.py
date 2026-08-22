"""SQLite access layer: connection management, migrations and small helpers."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence

from config.settings import settings
from utils.dates import now_local
from utils.logging_utils import get_logger

log = get_logger(__name__)
_LOCAL = threading.local()
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
SCHEMA_VERSION = 2


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Thread-local connection. Streamlit reruns share the connection per thread."""
    path = Path(db_path or settings.db_path)
    key = f"conn::{path}"
    conn = getattr(_LOCAL, key, None)
    if conn is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        setattr(_LOCAL, key, conn)
    return conn


def close_connection(db_path: Optional[Path] = None) -> None:
    """Close thread-local connections. Used by tests and by `manage.py reset`."""
    if db_path is not None:
        keys = [f"conn::{Path(db_path)}"]
    else:
        keys = [key for key in list(vars(_LOCAL)) if key.startswith("conn::")]
    for key in keys:
        conn = getattr(_LOCAL, key, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            try:
                delattr(_LOCAL, key)
            except AttributeError:
                pass


@contextmanager
def transaction(conn: Optional[sqlite3.Connection] = None) -> Iterator[sqlite3.Connection]:
    connection = conn or get_connection()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def init_db(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Create the schema if missing and record the migration version."""
    conn = get_connection(db_path)
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with transaction(conn):
        conn.executescript(schema)
    _apply_column_migrations(conn)
    with transaction(conn):
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        current = None if row is None else row["v"]
        if current is None or int(current) < SCHEMA_VERSION:
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, now_local().isoformat()),
            )
    return conn


# Columns added after the first release. `CREATE TABLE IF NOT EXISTS` will not add a
# column to a table that already exists, so existing databases are migrated here.
COLUMN_MIGRATIONS = {
    "pages": [
        ("content_type", "TEXT"),          # Publication | Blog | Podcast | Book | Course | Page
        ("slug_date", "TEXT"),             # date parsed from the URL slug
        ("authors", "TEXT"),               # JSON array — a page may have several
        ("depth", "INTEGER"),
        ("discovered_via", "TEXT"),
        ("is_gone", "INTEGER DEFAULT 0"),  # 404 or 410 on the most recent attempt
        ("body_quality", "TEXT"),          # ok | thin | empty
    ],
    "documents": [
        ("content_type", "TEXT"),
        ("quality", "TEXT"),
    ],
    "checklist_items": [
        ("reason", "TEXT"),
    ],
    "linkedin_posts": [
        ("body_text", "TEXT"),
        ("n_videos", "INTEGER"),
        ("language", "TEXT"),
        ("mentions", "TEXT"),
        ("tagged_people", "TEXT"),
        ("tagged_organizations", "TEXT"),
        ("external_links", "TEXT"),
        ("reading_time_seconds", "INTEGER"),
        ("content_hash", "TEXT"),
    ],
    "news_articles": [
        ("policy_score", "REAL"),
        ("policy_band", "TEXT"),
        ("source_type", "TEXT"),
        ("trust_tier", "TEXT"),
        ("author", "TEXT"),
        ("tags", "TEXT"),
        ("language", "TEXT"),
    ],
}


def _apply_column_migrations(conn: sqlite3.Connection) -> None:
    for table, columns in COLUMN_MIGRATIONS.items():
        try:
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        except sqlite3.Error:
            continue
        if not existing:
            continue
        for name, definition in columns:
            if name not in existing:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
                except sqlite3.OperationalError:
                    pass
    conn.commit()


def query(sql: str, params: Sequence[Any] = (), conn: Optional[sqlite3.Connection] = None) -> List[sqlite3.Row]:
    connection = conn or get_connection()
    return list(connection.execute(sql, tuple(params)).fetchall())


def query_one(sql: str, params: Sequence[Any] = (), conn: Optional[sqlite3.Connection] = None) -> Optional[sqlite3.Row]:
    connection = conn or get_connection()
    return connection.execute(sql, tuple(params)).fetchone()


def scalar(sql: str, params: Sequence[Any] = (), conn: Optional[sqlite3.Connection] = None, default: Any = 0) -> Any:
    row = query_one(sql, params, conn)
    if row is None:
        return default
    value = row[0]
    return default if value is None else value


def execute(sql: str, params: Sequence[Any] = (), conn: Optional[sqlite3.Connection] = None) -> int:
    connection = conn or get_connection()
    with transaction(connection):
        cursor = connection.execute(sql, tuple(params))
        return cursor.rowcount


def executemany(sql: str, rows: Iterable[Sequence[Any]], conn: Optional[sqlite3.Connection] = None) -> int:
    connection = conn or get_connection()
    payload = [tuple(row) for row in rows]
    if not payload:
        return 0
    with transaction(connection):
        cursor = connection.executemany(sql, payload)
        return cursor.rowcount


def upsert(table: str, row: Dict[str, Any], conflict_key: str, conn: Optional[sqlite3.Connection] = None) -> None:
    """Insert or update a single row keyed on `conflict_key`."""
    columns = list(row.keys())
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{col}=excluded.{col}" for col in columns if col != conflict_key)
    sql = (
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) "
        f"ON CONFLICT({conflict_key}) DO UPDATE SET {updates}"
    )
    execute(sql, [row[col] for col in columns], conn)


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> List[Dict[str, Any]]:
    return [dict(row) for row in rows]


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def loads(value: Any, default: Any = None) -> Any:
    if value in (None, "", b""):
        return default if default is not None else []
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default if default is not None else []


def set_state(key: str, value: Any) -> None:
    upsert(
        "app_state",
        {"key": key, "value": dumps(value), "updated_at": now_local().isoformat()},
        conflict_key="key",
    )


def get_state(key: str, default: Any = None) -> Any:
    row = query_one("SELECT value FROM app_state WHERE key = ?", (key,))
    if row is None:
        return default
    return loads(row["value"], default)


def record_job(job_name: str, status: str, detail: str = "", started_at: Optional[str] = None) -> None:
    execute(
        "INSERT INTO job_runs(job_name, started_at, finished_at, status, detail) VALUES (?,?,?,?,?)",
        (job_name, started_at or now_local().isoformat(), now_local().isoformat(), status, detail),
    )


def table_counts() -> Dict[str, int]:
    tables = [
        "pages", "documents", "chunks", "embeddings", "events", "linkedin_posts",
        "linkedin_daily", "news_articles", "correlations", "checklist_items", "priorities",
    ]
    counts: Dict[str, int] = {}
    for table in tables:
        try:
            counts[table] = int(scalar(f"SELECT COUNT(*) FROM {table}"))
        except sqlite3.Error:
            counts[table] = 0
    return counts
