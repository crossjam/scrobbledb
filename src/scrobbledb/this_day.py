"""FastAPI-backed, read-only "This Day in My Scrobbles" web app."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from contextlib import closing
from importlib.resources import files
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import click
from dateutil.tz import resolve_imaginary

from .config_utils import get_default_db_path

UTC = dt.timezone.utc
YEARS_TO_COMPARE = (0, 1, 5, 10)
REQUIRED_TABLES = {"artists", "albums", "tracks", "plays"}


class InvalidScrobbleTimestamp(ValueError):
    """A timestamp in the database cannot be interpreted as an instant."""


def _years_ago(day: dt.date, years: int) -> dt.date:
    """Return the corresponding calendar date, clamping leap day to Feb 28."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def _utc_bounds(day: dt.date, zone: ZoneInfo) -> tuple[str, str]:
    """Get a local calendar day's half-open interval as UTC ISO timestamps."""
    start = resolve_imaginary(dt.datetime.combine(day, dt.time.min, tzinfo=zone))
    end = resolve_imaginary(
        dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, tzinfo=zone)
    )
    return (
        start.astimezone(UTC).isoformat(timespec="seconds"),
        end.astimezone(UTC).isoformat(timespec="seconds"),
    )


def _as_utc(value: str) -> dt.datetime:
    timestamp = dt.datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _connect_readonly(database_path: Path) -> sqlite3.Connection:
    """Open a database using SQLite's read-only URI mode."""
    return sqlite3.connect(
        database_path.as_uri() + "?mode=ro", uri=True, timeout=5
    )


def _summarize_day(
    conn: sqlite3.Connection, day: dt.date, years_ago: int, zone: ZoneInfo
) -> dict:
    since, until = _utc_bounds(day, zone)
    start_utc = dt.datetime.fromisoformat(since)
    end_utc = dt.datetime.fromisoformat(until)
    # Stored timestamps are normally UTC, but imports and older databases may
    # contain naive or offset-bearing ISO strings. Fetch a safely widened,
    # indexable candidate range, then compare parsed instants below.
    candidate_since = (start_utc - dt.timedelta(days=2)).isoformat(timespec="seconds")
    candidate_until = (end_utc + dt.timedelta(days=2)).isoformat(timespec="seconds")
    rows = conn.execute(
        """
        SELECT
            p.timestamp,
            ar.id AS artist_id,
            ar.name AS artist,
            al.id AS album_id,
            al.title AS album,
            t.id AS track_id,
            t.title AS track
        FROM plays AS p
        JOIN tracks AS t ON t.id = p.track_id
        JOIN albums AS al ON al.id = t.album_id
        JOIN artists AS ar ON ar.id = al.artist_id
        WHERE p.timestamp >= ? AND p.timestamp < ?
        ORDER BY p.timestamp, p.track_id
        """,
        (candidate_since, candidate_until),
    ).fetchall()

    artist_counts: Counter[str] = Counter()
    artist_names: dict[str, str] = {}
    track_counts: Counter[str] = Counter()
    track_details: dict[str, tuple[str, str, str]] = {}
    album_ids = set()
    hours = [0] * 24
    matching_plays = []
    for row in rows:
        try:
            instant = _as_utc(row["timestamp"])
        except (OverflowError, TypeError, ValueError) as error:
            raise InvalidScrobbleTimestamp from error
        if start_utc <= instant < end_utc:
            matching_plays.append((instant, row))

    matching_plays.sort(key=lambda item: item[0])
    for instant, row in matching_plays:
        artist_id, artist = row["artist_id"], row["artist"]
        album_id = row["album_id"]
        track_id = row["track_id"]
        artist_counts[artist_id] += 1
        artist_names[artist_id] = artist
        track_counts[track_id] += 1
        track_details[track_id] = (artist, row["album"], row["track"])
        album_ids.add(album_id)
        hours[instant.astimezone(zone).hour] += 1

    top_tracks = [
        {
            "artist": track_details[track_id][0],
            "album": track_details[track_id][1],
            "track": track_details[track_id][2],
            "plays": count,
        }
        for track_id, count in sorted(
            track_counts.items(),
            key=lambda item: (-item[1], *track_details[item[0]]),
        )[:5]
    ]
    local_timestamps = [instant.astimezone(zone) for instant, _ in matching_plays]
    return {
        "years_ago": years_ago,
        "date": day.isoformat(),
        "scrobbles": len(matching_plays),
        "unique_artists": len(artist_counts),
        "unique_albums": len(album_ids),
        "unique_tracks": len(track_counts),
        "first_scrobble": local_timestamps[0].isoformat() if local_timestamps else None,
        "last_scrobble": local_timestamps[-1].isoformat() if local_timestamps else None,
        "top_artists": [
            {"artist": artist_names[artist_id], "plays": count}
            for artist_id, count in sorted(
                artist_counts.items(),
                key=lambda item: (-item[1], artist_names[item[0]], item[0]),
            )[:5]
        ],
        "top_tracks": top_tracks,
        "hourly_scrobbles": hours,
    }


def create_app(database: str | Path):
    """Create a FastAPI application that only reads the selected database."""
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.responses import HTMLResponse

    database_path = Path(database).expanduser().resolve()
    app = FastAPI(
        title="This Day in My Scrobbles",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index():
        html = files("scrobbledb").joinpath("this_day.html").read_text(encoding="utf-8")
        return HTMLResponse(html)

    @app.get("/api/this-day")
    def this_day(
        day: dt.date = Query(alias="date"),
        timezone_name: str = Query(alias="timezone", min_length=1, max_length=64),
    ):
        if day.year <= max(YEARS_TO_COMPARE) + 1:
            raise HTTPException(
                status_code=422,
                detail=f"Date must be in year {max(YEARS_TO_COMPARE) + 2} or later.",
            )
        try:
            zone = ZoneInfo(timezone_name)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise HTTPException(status_code=422, detail="Unknown IANA timezone.") from error
        if not database_path.is_file():
            raise HTTPException(status_code=503, detail="Scrobbledb database was not found.")

        try:
            with closing(_connect_readonly(database_path)) as conn:
                conn.row_factory = sqlite3.Row
                existing = {
                    row["name"]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                missing = REQUIRED_TABLES - existing
                if missing:
                    raise HTTPException(
                        status_code=503,
                        detail="Database is not initialized; missing tables: "
                        + ", ".join(sorted(missing)),
                    )
                comparisons = [
                    _summarize_day(conn, _years_ago(day, years), years, zone)
                    for years in YEARS_TO_COMPARE
                ]
        except InvalidScrobbleTimestamp as error:
            raise HTTPException(
                status_code=503,
                detail="Database contains a malformed scrobble timestamp.",
            ) from error
        except sqlite3.Error as error:
            raise HTTPException(
                status_code=503, detail="Could not read the scrobbledb database."
            ) from error
        return {
            "selected_date": day.isoformat(),
            "timezone": timezone_name,
            "comparisons": comparisons,
        }

    return app


@click.command("this-day")
@click.option(
    "-d",
    "--database",
    type=click.Path(file_okay=True, dir_okay=False, path_type=Path),
    default=None,
    help="Database path (default: XDG data directory).",
)
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    help="Interface to listen on. Non-local hosts expose your listening history.",
)
@click.option(
    "--port",
    type=click.IntRange(1, 65535),
    default=8010,
    show_default=True,
)
def this_day(database: Path | None, host: str, port: int) -> None:
    """Compare this day with your scrobbles today and 1, 5, and 10 years ago."""
    database = (database or Path(get_default_db_path())).expanduser()
    if not database.is_file():
        raise click.ClickException(
            f"Database not found: {database}. Run `scrobbledb config init` first."
        )
    try:
        import uvicorn

        app = create_app(database)
    except ImportError as error:
        raise click.ClickException(
            "The web app needs the 'this-day' extra. Install it with "
            "`uv sync --extra this-day` or `pip install 'scrobbledb[this-day]'`."
        ) from error
    click.echo(f"Serving This Day in My Scrobbles at http://{host}:{port}/")
    uvicorn.run(app, host=host, port=port, log_level="warning")
