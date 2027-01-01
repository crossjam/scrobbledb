"""FastAPI-backed, read-only "This Day in Scrobbles" web app."""

import asyncio
import datetime as dt
from collections import Counter, defaultdict
from contextlib import closing
from html import escape as escape_html
from importlib.resources import files
from pathlib import Path
import re
import sqlite3
from statistics import median
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.tz import resolve_imaginary

UTC = dt.timezone.utc
MAX_UTC = dt.datetime.max.replace(tzinfo=UTC)
LOOKUP_PADDING = dt.timedelta(days=2)
YEARS_TO_COMPARE = (0, 1, 5, 10)
REQUIRED_TABLES = {"artists", "albums", "tracks", "plays"}
MIX_WORDING = re.compile(
    r"\b(?:dj[\s-]*mix|dj[\s-]*set|essential\s+mix|continuous\s+(?:mix|set)"
    r"|live\s+mix|boiler\s+room|radio\s+set)\b",
    re.IGNORECASE,
)
ID_TRACK_WORDING = re.compile(
    r"^\s*ID(?:[\s-]*#?\s*\d+)?(?:\s*(?:\([^)]*\)|\[[^\]]*\]))*\s*$",
    re.IGNORECASE,
)
MIN_KNOWN_ALBUM_TRACKS = 3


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


def _month_bounds(year: int, month: int, zone: ZoneInfo) -> tuple[dt.date, dt.date]:
    """Return the first day of a month and the first day of the following month."""
    first = dt.date(year, month, 1)
    if month == 12:
        following = dt.date(year + 1, 1, 1)
    else:
        following = dt.date(year, month + 1, 1)
    return first, following


def _as_utc(value: str) -> dt.datetime:
    timestamp = dt.datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _period_counts(
    conn: sqlite3.Connection,
    first_day: dt.date,
    following_period: dt.date,
    zone: ZoneInfo,
    *,
    time_limit_ms: int | None = None,
) -> list[int]:
    """Count local-calendar-day scrobbles for a period in one indexed query."""
    start_utc = dt.datetime.fromisoformat(_utc_bounds(first_day, zone)[0])
    end_utc = dt.datetime.fromisoformat(_utc_bounds(following_period, zone)[0])
    candidate_since = (start_utc - LOOKUP_PADDING).isoformat(timespec="seconds")
    if end_utc > MAX_UTC - LOOKUP_PADDING:
        candidate_until = MAX_UTC.isoformat(timespec="seconds")
    else:
        candidate_until = (end_utc + LOOKUP_PADDING).isoformat(timespec="seconds")

    counts = [0] * (following_period - first_day).days
    rows = _fetchall(
        conn,
        "SELECT timestamp FROM plays WHERE timestamp >= ? AND timestamp < ?",
        (candidate_since, candidate_until),
        time_limit_ms=time_limit_ms,
    )
    for row in rows:
        try:
            instant = _as_utc(row["timestamp"])
        except (OverflowError, TypeError, ValueError) as error:
            raise InvalidScrobbleTimestamp from error
        if start_utc <= instant < end_utc:
            local_date = instant.astimezone(zone).date()
            counts[(local_date - first_day).days] += 1
    return counts


def _connect_readonly(database_path: Path) -> sqlite3.Connection:
    """Open a database using SQLite's read-only URI mode."""
    return sqlite3.connect(
        database_path.as_uri() + "?mode=ro", uri=True, timeout=5
    )


def _fetchall(
    conn: sqlite3.Connection,
    sql: str,
    params: tuple[str, ...] = (),
    *,
    time_limit_ms: int | None = None,
) -> list[sqlite3.Row]:
    """Fetch a complete query result, optionally under Datasette's SQL limit."""
    if time_limit_ms is None:
        return conn.execute(sql, params).fetchall()

    from datasette.database import sqlite_timelimit

    with sqlite_timelimit(conn, time_limit_ms):
        return conn.execute(sql, params).fetchall()


def _matching_plays(
    conn: sqlite3.Connection,
    day: dt.date,
    zone: ZoneInfo,
    *,
    time_limit_ms: int | None = None,
) -> list[tuple[dt.datetime, sqlite3.Row]]:
    since, until = _utc_bounds(day, zone)
    start_utc = dt.datetime.fromisoformat(since)
    end_utc = dt.datetime.fromisoformat(until)
    # Stored timestamps are normally UTC, but imports and older databases may
    # contain naive or offset-bearing ISO strings. Fetch a safely widened,
    # indexable candidate range, then compare parsed instants below.
    candidate_since = (start_utc - dt.timedelta(days=2)).isoformat(timespec="seconds")
    # A date near datetime.max can have a valid local-day boundary, while the
    # widened lookup range would otherwise overflow at its upper end. Check
    # before adding the padding: adding first and clamping afterwards is
    # already too late for datetime.max.
    if end_utc > MAX_UTC - LOOKUP_PADDING:
        candidate_until = MAX_UTC.isoformat(timespec="seconds")
    else:
        candidate_until = (end_utc + LOOKUP_PADDING).isoformat(
            timespec="seconds"
        )
    rows = _fetchall(
        conn,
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
        time_limit_ms=time_limit_ms,
    )

    matching_plays = []
    for row in rows:
        try:
            instant = _as_utc(row["timestamp"])
        except (OverflowError, TypeError, ValueError) as error:
            raise InvalidScrobbleTimestamp from error
        if start_utc <= instant < end_utc:
            matching_plays.append((instant, row))

    matching_plays.sort(key=lambda item: (item[0], item[1]["track_id"]))
    return matching_plays


def _album_title_key(title: str | None) -> str:
    return " ".join((title or "").split()).casefold()


def _known_album_track_ids(
    conn: sqlite3.Connection, *, time_limit_ms: int | None = None
) -> dict[str, set[str]]:
    """Return distinct locally stored track IDs grouped by normalized album title."""
    tracks_by_title: dict[str, set[str]] = defaultdict(set)
    for row in _fetchall(
        conn,
        """
        SELECT al.title AS album, t.id AS track_id
        FROM tracks AS t
        JOIN albums AS al ON al.id = t.album_id
        """,
        time_limit_ms=time_limit_ms,
    ):
        tracks_by_title[_album_title_key(row["album"])].add(row["track_id"])
    return tracks_by_title


def _summarize_day(
    conn: sqlite3.Connection,
    day: dt.date,
    years_ago: int,
    zone: ZoneInfo,
    *,
    time_limit_ms: int | None = None,
) -> dict:
    matching_plays = _matching_plays(
        conn, day, zone, time_limit_ms=time_limit_ms
    )
    artist_counts: Counter[str] = Counter()
    artist_names: dict[str, str] = {}
    track_counts: Counter[str] = Counter()
    track_details: dict[str, tuple[str, str, str]] = {}
    album_ids = set()
    hours = [0] * 24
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


def _explicit_mix_label(row: sqlite3.Row) -> tuple[str, str] | None:
    for field, value in (("album", row["album"]), ("track", row["track"])):
        if value and MIX_WORDING.search(value):
            return field, value
    return None


def _album_cluster(
    run: list[tuple[dt.datetime, sqlite3.Row]],
    known_album_track_ids: dict[str, set[str]],
    zone: ZoneInfo,
) -> dict | None:
    """Classify an album-title run and assess its locally known track coverage."""
    title = run[0][1]["album"]
    if len(run) < 2 or not title:
        return None

    known_tracks = known_album_track_ids.get(_album_title_key(title), set())
    played_track_ids = {row["track_id"] for _, row in run}
    id_track_ids = {
        row["track_id"]
        for _, row in run
        if ID_TRACK_WORDING.match(row["track"])
    }
    artist_count = len({row["artist_id"] for _, row in run})
    gaps = [
        (following[0] - previous[0]).total_seconds() / 60
        for previous, following in zip(run, run[1:])
    ]
    short_gap_share = sum(gap <= 10 for gap in gaps) / len(gaps) if gaps else 0.0
    explicit_mix_title = bool(MIX_WORDING.search(title))
    id_track_mix = (
        (
            len(id_track_ids) >= 2
            and len(run) >= 5
            and artist_count >= 4
            and short_gap_share >= 0.6
        )
        or (
            len(id_track_ids) >= 1
            and len(run) >= 8
            and artist_count >= 5
            and short_gap_share >= 0.8
        )
    )
    is_dj_mix = explicit_mix_title or id_track_mix
    if explicit_mix_title:
        mix_evidence = "Album title explicitly includes DJ mix/set wording."
    elif id_track_mix:
        mix_evidence = (
            f"{len(id_track_ids)} ID-style tracks in a {len(run)}-play run "
            f"across {artist_count} artists with short gaps."
        )
    else:
        mix_evidence = None
    return {
        "name": title,
        "play_count": len(run),
        "unique_tracks": len(played_track_ids),
        "known_track_count": len(known_tracks),
        "id_track_count": len(id_track_ids),
        "is_dj_mix": is_dj_mix,
        "mix_confidence": "high" if is_dj_mix else None,
        "mix_evidence": mix_evidence,
        "possible_complete_album": (
            not is_dj_mix
            and len(known_tracks) >= MIN_KNOWN_ALBUM_TRACKS
            and known_tracks.issubset(played_track_ids)
        ),
        "start": run[0][0].astimezone(zone).isoformat(),
        "end": run[-1][0].astimezone(zone).isoformat(),
    }


def _sessionize_day(
    matching_plays: list[tuple[dt.datetime, sqlite3.Row]],
    zone: ZoneInfo,
    gap_minutes: int,
    known_album_track_ids: dict[str, set[str]],
) -> list[dict]:
    """Group a day's plays by inactivity and attach explainable mix clues."""
    groups: list[list[tuple[dt.datetime, sqlite3.Row]]] = []
    current: list[tuple[dt.datetime, sqlite3.Row]] = []
    max_gap = dt.timedelta(minutes=gap_minutes)
    for play in matching_plays:
        if current and play[0] - current[-1][0] > max_gap:
            groups.append(current)
            current = []
        current.append(play)
    if current:
        groups.append(current)

    sessions = []
    for number, group in enumerate(groups, start=1):
        artist_counts = Counter(row["artist_id"] for _, row in group)
        album_counts = Counter(row["album_id"] for _, row in group)
        gaps = [
            (following[0] - previous[0]).total_seconds() / 60
            for previous, following in zip(group, group[1:])
        ]
        short_gap_share = (
            sum(gap <= 10 for gap in gaps) / len(gaps) if gaps else 0.0
        )
        album_share = max(album_counts.values()) / len(group)
        plays = [
            {
                "timestamp": instant.astimezone(zone).isoformat(),
                "artist": row["artist"],
                "album": row["album"],
                "track": row["track"],
            }
            for instant, row in group
        ]

        mix_runs: list[list[tuple[str, str, dt.datetime, dict, sqlite3.Row]]] = []
        current_run: list[tuple[str, str, dt.datetime, dict, sqlite3.Row]] = []
        current_key: tuple[str, str] | None = None
        for (instant, row), play in zip(group, plays):
            label = _explicit_mix_label(row)
            if label and label[0] != "track":
                label = None
            key = (label[0], label[1].casefold()) if label else None
            if key != current_key:
                if len(current_run) >= 2:
                    mix_runs.append(current_run)
                current_run = []
                current_key = key
            if label:
                current_run.append((label[0], label[1], instant, play, row))
        if len(current_run) >= 2:
            mix_runs.append(current_run)
        track_mix_clusters = []
        for run in mix_runs:
            album_titles = {_album_title_key(item[4]["album"]) for item in run}
            album_title = run[0][4]["album"] if len(album_titles) == 1 else None
            played_track_ids = {item[4]["track_id"] for item in run}
            id_track_ids = {
                item[4]["track_id"]
                for item in run
                if ID_TRACK_WORDING.match(item[4]["track"])
            }
            track_mix_clusters.append(
                {
                    "field": run[0][0],
                    "name": run[0][1],
                    "play_count": len(run),
                    "unique_tracks": len(played_track_ids),
                    "known_track_count": (
                        len(known_album_track_ids.get(_album_title_key(album_title), set()))
                        if album_title
                        else 0
                    ),
                    "id_track_count": len(id_track_ids),
                    "is_dj_mix": True,
                    "mix_confidence": "high",
                    "mix_evidence": "Track title explicitly includes DJ/set wording.",
                    "possible_complete_album": False,
                    "start": run[0][2].astimezone(zone).isoformat(),
                    "end": run[-1][2].astimezone(zone).isoformat(),
                }
            )

        album_runs: list[list[tuple[dt.datetime, sqlite3.Row]]] = []
        current_album_run: list[tuple[dt.datetime, sqlite3.Row]] = []
        current_album_key = None
        for item in group:
            album_key = _album_title_key(item[1]["album"])
            if album_key != current_album_key:
                if len(current_album_run) >= 2:
                    album_runs.append(current_album_run)
                current_album_run = []
                current_album_key = album_key
            current_album_run.append(item)
        if len(current_album_run) >= 2:
            album_runs.append(current_album_run)
        # Track-wording clusters are carved out of album runs before album
        # classification.  A track mix can be only a prefix, suffix, or
        # middle of a same-album run; filtering by album title alone would
        # otherwise discard the useful remainder of that run.
        track_mix_rows = {
            id(item[4]) for run in mix_runs for item in run
        }
        split_album_runs: list[list[tuple[dt.datetime, sqlite3.Row]]] = []
        for run in album_runs:
            remainder: list[tuple[dt.datetime, sqlite3.Row]] = []
            for item in run:
                if id(item[1]) in track_mix_rows:
                    if len(remainder) >= 2:
                        split_album_runs.append(remainder)
                    remainder = []
                else:
                    remainder.append(item)
            if len(remainder) >= 2:
                split_album_runs.append(remainder)
        classified_album_clusters = [
            cluster
            for run in split_album_runs
            if (cluster := _album_cluster(run, known_album_track_ids, zone))
        ]
        mix_album_clusters = [
            cluster for cluster in classified_album_clusters if cluster["is_dj_mix"]
        ]
        album_clusters = [
            cluster for cluster in classified_album_clusters if not cluster["is_dj_mix"]
        ]
        mix_clusters = track_mix_clusters + [
            {**cluster, "field": "album"} for cluster in mix_album_clusters
        ]
        clustered_labels = {
            (run[0][0], run[0][1].casefold()) for run in mix_runs
        } | {
            ("album", cluster["name"].casefold())
            for cluster in mix_album_clusters
        }

        signals = []
        seen_hints = set()
        for _, row in group:
            for field, value in (("track", row["track"]), ("album", row["album"])):
                if value and (field, value.casefold()) in clustered_labels:
                    continue
                if (
                    value
                    and MIX_WORDING.search(value)
                    and (field, value) not in seen_hints
                ):
                    seen_hints.add((field, value))
                    signals.append(
                        {
                            "kind": "metadata",
                            "detail": f'{field.title()} metadata: "{value}"',
                        }
                    )

        play_count = len(group)
        artist_count = len(artist_counts)
        album_count = len(album_counts)
        if (
            play_count >= 8
            and artist_count >= 5
            and album_count >= 5
            and artist_count / play_count >= 0.6
            and album_count / play_count >= 0.6
            and short_gap_share >= 0.8
            and album_share <= 0.5
        ):
            signals.append(
                {
                    "kind": "sequence",
                    "detail": (
                        f"{play_count} plays across {artist_count} artists and "
                        f"{album_count} albums; {short_gap_share:.0%} of gaps "
                        "are 10 minutes or less"
                    ),
                }
            )

        sessions.append(
            {
                "number": number,
                "start": plays[0]["timestamp"],
                "end": plays[-1]["timestamp"],
                "play_count": play_count,
                "unique_artists": artist_count,
                "unique_albums": album_count,
                "median_gap_minutes": round(median(gaps), 1) if gaps else None,
                "possible_mix": bool(signals or mix_clusters),
                "high_confidence_mix": bool(mix_clusters),
                "mix_signals": signals,
                "mix_clusters": mix_clusters,
                "album_clusters": album_clusters,
                "plays": plays,
            }
        )
    return sessions


def create_app(database: str | Path, *, datasette_database=None):
    """Create a FastAPI application that only reads the selected database."""
    from fastapi import FastAPI, HTTPException, Query, Request
    from fastapi.responses import HTMLResponse, JSONResponse

    database_path = Path(database).expanduser().resolve()
    app = FastAPI(
        title="This Day in Scrobbles",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    query_time_limit_ms = (
        datasette_database.ds.sql_time_limit_ms
        if datasette_database is not None
        else None
    )

    def read_directly(operation):
        with closing(_connect_readonly(database_path)) as conn:
            conn.row_factory = sqlite3.Row
            return operation(conn)

    async def read_database(operation):
        if datasette_database is None:
            return await asyncio.to_thread(read_directly, operation)

        def read_from_prepared_connection(conn):
            conn.row_factory = sqlite3.Row
            return operation(conn)

        return await datasette_database.execute_fn(read_from_prepared_connection)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index():
        html = files("scrobbledb").joinpath("this_day.html").read_text(encoding="utf-8")
        if datasette_database is not None:
            database_url = datasette_database.ds.urls.database(
                datasette_database.name
            )
            database_url = escape_html(f"{database_url.rstrip('/')}/", quote=True)
            html = html.replace(
                'href="__DATASETTE_URL__" hidden',
                f'href="{database_url}"',
            )
        return HTMLResponse(html)

    @app.get("/api/whoami")
    def whoami(request: Request):
        """Report the exe.dev proxy identity forwarded for this request."""
        user_id = request.headers.get("x-exedev-userid")
        headers = {"Cache-Control": "private, no-store"}
        if not user_id:
            return JSONResponse(
                {"detail": "No authenticated exe.dev identity was provided."},
                status_code=401,
                headers=headers,
            )

        return JSONResponse(
            {
                "user_id": user_id,
                "email": request.headers.get("x-exedev-email"),
            },
            headers=headers,
        )

    @app.get("/api/this-day")
    async def this_day(
        day: dt.date = Query(alias="date"),
        timezone_name: str = Query(alias="timezone", min_length=1, max_length=64),
    ):
        if day.year <= max(YEARS_TO_COMPARE) + 1:
            raise HTTPException(
                status_code=422,
                detail=f"Date must be in year {max(YEARS_TO_COMPARE) + 2} or later.",
            )
        if day == dt.date.max:
            raise HTTPException(
                status_code=422,
                detail="Date must be earlier than 9999-12-31.",
            )
        try:
            zone = ZoneInfo(timezone_name)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise HTTPException(status_code=422, detail="Unknown IANA timezone.") from error
        if not database_path.is_file():
            raise HTTPException(status_code=503, detail="Scrobbledb database was not found.")

        try:
            def summarize(conn):
                existing = {
                    row["name"]
                    for row in _fetchall(
                        conn,
                        "SELECT name FROM sqlite_master WHERE type = 'table'",
                        time_limit_ms=query_time_limit_ms,
                    )
                }
                missing = REQUIRED_TABLES - existing
                if missing:
                    raise HTTPException(
                        status_code=503,
                        detail="Database is not initialized; missing tables: "
                        + ", ".join(sorted(missing)),
                    )
                return [
                    _summarize_day(
                        conn,
                        _years_ago(day, years),
                        years,
                        zone,
                        time_limit_ms=query_time_limit_ms,
                    )
                    for years in YEARS_TO_COMPARE
                ]
            comparisons = await read_database(summarize)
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

    @app.get("/api/month")
    async def month(
        year: int = Query(ge=12, le=9998),
        month_number: int = Query(alias="month", ge=1, le=12),
        timezone_name: str = Query(alias="timezone", min_length=1, max_length=64),
    ):
        try:
            zone = ZoneInfo(timezone_name)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise HTTPException(status_code=422, detail="Unknown IANA timezone.") from error
        if not database_path.is_file():
            raise HTTPException(status_code=503, detail="Scrobbledb database was not found.")

        try:
            def summarize_month(conn):
                existing = {
                    row["name"]
                    for row in _fetchall(
                        conn,
                        "SELECT name FROM sqlite_master WHERE type = 'table'",
                        time_limit_ms=query_time_limit_ms,
                    )
                }
                missing = REQUIRED_TABLES - existing
                if missing:
                    raise HTTPException(
                        status_code=503,
                        detail="Database is not initialized; missing tables: "
                        + ", ".join(sorted(missing)),
                    )
                first_day, following_month = _month_bounds(year, month_number, zone)
                monthly_counts = _period_counts(
                    conn,
                    first_day,
                    following_month,
                    zone,
                    time_limit_ms=query_time_limit_ms,
                )
                yearly_counts = _period_counts(
                    conn,
                    dt.date(year, 1, 1),
                    dt.date(year + 1, 1, 1),
                    zone,
                    time_limit_ms=query_time_limit_ms,
                )
                return monthly_counts, yearly_counts

            counts, year_counts = await read_database(summarize_month)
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
            "year": year,
            "month": month_number,
            "timezone": timezone_name,
            "days": counts,
            "total": sum(counts),
            "days_played": sum(count > 0 for count in counts),
            "year_days": year_counts,
        }

    @app.get("/api/day")
    async def day_detail(
        day: dt.date = Query(alias="date"),
        timezone_name: str = Query(alias="timezone", min_length=1, max_length=64),
        gap_minutes: int = Query(default=30, ge=5, le=180),
    ):
        if day.year <= max(YEARS_TO_COMPARE) + 1:
            raise HTTPException(
                status_code=422,
                detail=f"Date must be in year {max(YEARS_TO_COMPARE) + 2} or later.",
            )
        if day == dt.date.max:
            raise HTTPException(
                status_code=422,
                detail="Date must be earlier than 9999-12-31.",
            )
        try:
            zone = ZoneInfo(timezone_name)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise HTTPException(status_code=422, detail="Unknown IANA timezone.") from error
        if not database_path.is_file():
            raise HTTPException(status_code=503, detail="Scrobbledb database was not found.")

        try:
            def build_detail(conn):
                existing = {
                    row["name"]
                    for row in _fetchall(
                        conn,
                        "SELECT name FROM sqlite_master WHERE type = 'table'",
                        time_limit_ms=query_time_limit_ms,
                    )
                }
                missing = REQUIRED_TABLES - existing
                if missing:
                    raise HTTPException(
                        status_code=503,
                        detail="Database is not initialized; missing tables: "
                        + ", ".join(sorted(missing)),
                    )
                plays = _matching_plays(
                    conn, day, zone, time_limit_ms=query_time_limit_ms
                )
                known_album_track_ids = (
                    _known_album_track_ids(
                        conn, time_limit_ms=query_time_limit_ms
                    )
                    if plays
                    else {}
                )
                sessions = _sessionize_day(
                    plays, zone, gap_minutes, known_album_track_ids
                )
                return plays, sessions
            plays, sessions = await read_database(build_detail)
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
            "date": day.isoformat(),
            "timezone": timezone_name,
            "gap_minutes": gap_minutes,
            "play_count": len(plays),
            "sessions": sessions,
        }

    return app
