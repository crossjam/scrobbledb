"""Durable history of successful Last.fm synchronization runs."""

import datetime as dt

from sqlite_utils import Database

SYNC_RUNS_TABLE = "sync_runs"
UTC = dt.timezone.utc


def utc_now() -> dt.datetime:
    """Return an aware UTC timestamp for a sync boundary."""
    return dt.datetime.now(UTC)


def _iso_utc(value: dt.datetime | str | None) -> str | None:
    """Store sync timestamps in a consistent, sortable UTC representation."""
    if value is None:
        return None
    if isinstance(value, str):
        value = dt.datetime.fromisoformat(value)
    if value.tzinfo is None:
        # Match the CLI/Last.fm parser: naive bounds are local wall time.
        value = value.astimezone()
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def ensure_sync_runs_table(db: Database) -> None:
    """Create the operational table when an older database first syncs."""
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_runs (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            operation TEXT NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT NOT NULL,
            since TEXT,
            until TEXT,
            until_exclusive INTEGER NOT NULL CHECK (until_exclusive IN (0, 1)),
            expected_count INTEGER NOT NULL CHECK (expected_count >= 0),
            fetched_count INTEGER NOT NULL CHECK (fetched_count >= 0),
            added_count INTEGER NOT NULL CHECK (added_count >= 0),
            removed_count INTEGER NOT NULL CHECK (removed_count >= 0),
            unchanged_count INTEGER NOT NULL CHECK (unchanged_count >= 0),
            preserved_count INTEGER NOT NULL CHECK (preserved_count >= 0),
            complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
            changed INTEGER NOT NULL CHECK (changed IN (0, 1))
        )
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_sync_runs_completed_at
        ON sync_runs(completed_at, id)
        """
    )


def record_sync_run(
    db: Database,
    *,
    source: str,
    operation: str,
    started_at: dt.datetime,
    completed_at: dt.datetime,
    since: dt.datetime | None,
    until: dt.datetime | None,
    until_exclusive: bool,
    expected_count: int,
    fetched_count: int,
    added_count: int,
    removed_count: int,
    unchanged_count: int,
    preserved_count: int = 0,
) -> None:
    """Append a completed sync and summarize changes to play rows."""
    ensure_sync_runs_table(db)
    db.table("sync_runs").insert(
        {
            "source": source,
            "operation": operation,
            "started_at": _iso_utc(started_at),
            "completed_at": _iso_utc(completed_at),
            "since": _iso_utc(since),
            "until": _iso_utc(until),
            "until_exclusive": int(until_exclusive),
            "expected_count": expected_count,
            "fetched_count": fetched_count,
            "added_count": added_count,
            "removed_count": removed_count,
            "unchanged_count": unchanged_count,
            "preserved_count": preserved_count,
            "complete": int(fetched_count == expected_count),
            "changed": int(bool(added_count or removed_count)),
        },
        pk="id",
    )
    db.conn.commit()
