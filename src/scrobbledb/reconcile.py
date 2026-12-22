"""Reconcile a bounded play-history window against Last.fm."""

from __future__ import annotations

import datetime as dt
import json
import math
from collections import defaultdict, deque
import unicodedata

import click
from rich.console import Console

from . import lastfm
from . import sync_history
from .command_utils import check_database, database_option
from .config_utils import get_default_auth_path, get_default_db_path
from .domain_queries import parse_relative_time

console = Console()
UTC = dt.timezone.utc


def _stored_utc(value: dt.datetime) -> dt.datetime:
    """Normalize an event timestamp, interpreting naive stored values as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _event_timestamp(value: dt.datetime | str) -> int:
    if isinstance(value, str):
        value = dt.datetime.fromisoformat(value)
    return int(_stored_utc(value).timestamp())


def _normalized_name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def _event_key(timestamp: dt.datetime | str, artist: str, track: str) -> tuple:
    """Stable scrobble identity across changing/synthesized track IDs."""
    return (
        _event_timestamp(timestamp),
        _normalized_name(artist),
        _normalized_name(track),
    )


def _plan_reconciliation(remote_rows: list[dict], local_rows: list[tuple], prune: bool):
    """
    Match by the database PK first, then by timestamp/artist/title.

    The fallback matters when Last.fm changes or supplies an MBID after an
    earlier import synthesized a different local ID. Without it, repeatedly
    fetching the same scrobble creates duplicate play rows.
    """
    local_by_pk = defaultdict(deque)
    local_by_event = defaultdict(deque)
    for row in local_rows:
        # row: timestamp, track_id, artist, title, album
        local_by_pk[(row[1], _event_timestamp(row[0]))].append(row)
        local_by_event[_event_key(row[0], row[2], row[3])].append(row)

    matched_local_ids = set()
    unmatched_remote = []
    unchanged = 0

    # Match exact database identities first, so a semantic fallback cannot
    # consume the local row that is an exact match for a later API entry.
    for remote in remote_rows:
        timestamp = remote["play"]["timestamp"]
        pk = (remote["play"]["track_id"], _event_timestamp(timestamp))
        queue = local_by_pk[pk]
        while queue and id(queue[0]) in matched_local_ids:
            queue.popleft()
        if queue:
            matched_local_ids.add(id(queue.popleft()))
            unchanged += 1
        else:
            unmatched_remote.append(remote)

    additions = []
    for remote in unmatched_remote:
        key = _event_key(
            remote["play"]["timestamp"],
            remote["artist"]["name"],
            remote["track"]["title"],
        )
        queue = local_by_event[key]
        while queue and id(queue[0]) in matched_local_ids:
            queue.popleft()
        if queue:
            matched_local_ids.add(id(queue.popleft()))
            unchanged += 1
        else:
            additions.append(remote)

    removals = [
        row for row in local_rows if id(row) not in matched_local_ids
    ] if prune else []
    preserved_local_only = len(local_rows) - len(matched_local_ids) if not prune else 0

    # A duplicate source event with an already-matched PK cannot be represented
    # as another row in this schema. Detect it before any writes rather than
    # silently upserting over the existing play.
    local_pks = {
        (row[1], _event_timestamp(row[0]))
        for row in local_rows
    }
    add_pks = [
        (
            row["play"]["track_id"],
            _event_timestamp(row["play"]["timestamp"]),
        )
        for row in additions
    ]
    if len(set(add_pks)) != len(add_pks) or any(pk in local_pks for pk in add_pks):
        raise click.ClickException(
            "Last.fm returned multiple scrobbles that collide with the "
            "database's (timestamp, track_id) key; no changes were made."
        )

    return additions, removals, unchanged, preserved_local_only


def _parse_bound(label: str, value: str) -> dt.datetime:
    parsed = parse_relative_time(value)
    if parsed is None:
        raise click.ClickException(f"Cannot interpret {label} date/time: {value!r}")
    # Naive date expressions from the parser use the host's local clock.
    return parsed.astimezone(UTC)


@click.command()
@database_option
@click.option(
    "-a",
    "--auth",
    type=click.Path(file_okay=True, dir_okay=False, allow_dash=False, exists=True),
    default=None,
    help="Path to Last.fm auth data (default: XDG data directory).",
)
@click.option(
    "--since-date",
    required=True,
    metavar="DATE",
    help="Inclusive start of the window (ISO 8601; offset-aware values recommended).",
)
@click.option(
    "--until-date",
    required=True,
    metavar="DATE",
    help="Exclusive end of the window (ISO 8601; offset-aware values recommended).",
)
@click.option(
    "--add-only",
    is_flag=True,
    help="Add missing scrobbles without removing local-only or duplicate rows.",
)
@click.option(
    "--allow-empty",
    is_flag=True,
    help="Permit pruning a non-empty local window when Last.fm returns zero plays.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Report the reconciliation plan without changing the database.",
)
@click.pass_context
def reconcile(ctx, database, auth, since_date, until_date, add_only, allow_empty, dry_run):
    """Reconcile a time window against an uncached Last.fm snapshot.

    By default, adds plays missing from Last.fm and removes local-only plays
    and duplicate representations in the selected window. Use --add-only for
    safe catch-up scans that must never delete local history.
    """
    since = _parse_bound("start", since_date)
    until = _parse_bound("end", until_date)
    if since >= until:
        raise click.ClickException("--since-date must be earlier than --until-date.")
    sync_started_at = sync_history.utc_now()

    # The API accepts inclusive integer-second bounds; the CLI window is
    # explicitly half-open [since, until).
    api_from = math.ceil(since.timestamp())
    api_to = math.ceil(until.timestamp()) - 1
    if api_from > api_to:
        raise click.ClickException("The selected window contains no whole-second timestamps.")
    api_since = dt.datetime.fromtimestamp(api_from, UTC)
    api_until = dt.datetime.fromtimestamp(api_to, UTC)

    if database is None:
        database = get_default_db_path()
    if auth is None:
        auth = get_default_auth_path()

    db = check_database(ctx, database)
    try:
        required_tables = {"artists", "albums", "tracks", "plays"}
        missing_tables = required_tables - set(db.table_names())
        if missing_tables:
            raise click.ClickException(
                "Database is missing required tables: "
                + ", ".join(sorted(missing_tables))
            )

        try:
            with open(auth, encoding="utf-8") as auth_file:
                auth_data = json.load(auth_file)
        except (OSError, json.JSONDecodeError) as error:
            raise click.ClickException(f"Cannot read auth file {auth!r}: {error}") from error

        session_key = auth_data.get("lastfm_session_key")
        if not session_key:
            raise click.ClickException(
                "No Last.fm session key found. Run `scrobbledb auth` first."
            )

        try:
            network = lastfm.get_network(
                auth_data["lastfm_network"],
                key=auth_data["lastfm_api_key"],
                secret=auth_data["lastfm_shared_secret"],
                session_key=session_key,
            )
            user = network.get_user(auth_data["lastfm_username"])
            expected_count = lastfm.recent_tracks_count(
                user, api_since, api_until, cacheable=False
            )
            remote_rows = list(
                lastfm.recent_tracks(
                    user, api_since, api_until, cacheable=False
                )
            )
        except Exception as error:
            raise click.ClickException(f"Could not fetch a complete Last.fm snapshot: {error}") from error

        if len(remote_rows) != expected_count:
            raise click.ClickException(
                f"Last.fm count said {expected_count} plays but returned "
                f"{len(remote_rows)}; no database changes were made."
            )

        # Use whole-second UTC prefixes for the indexed candidate lookup.
        # Comparing offset-suffixed ISO strings directly would sort "+" before
        # "." and exclude some fractional timestamps at the window edges.
        since_prefix = since.replace(tzinfo=None).isoformat(timespec="seconds")
        until_prefix = api_until.replace(tzinfo=None) + dt.timedelta(seconds=1)
        try:
            candidates = db.conn.execute(
                """
                SELECT p.timestamp, p.track_id, ar.name, t.title, al.title
                FROM plays AS p
                JOIN tracks AS t ON t.id = p.track_id
                JOIN albums AS al ON al.id = t.album_id
                JOIN artists AS ar ON ar.id = al.artist_id
                WHERE p.timestamp >= ? AND p.timestamp < ?
                """,
                (since_prefix, until_prefix.isoformat(timespec="seconds")),
            )
            local_rows = [
                tuple(row)
                for row in candidates
                if since <= _stored_utc(dt.datetime.fromisoformat(row[0])) < until
            ]
        except Exception as error:
            raise click.ClickException(f"Could not read the selected play window: {error}") from error

        additions, removals, unchanged, preserved = _plan_reconciliation(
            remote_rows, local_rows, prune=not add_only
        )

        if expected_count == 0 and local_rows and not add_only and not allow_empty:
            raise click.ClickException(
                "Last.fm returned no plays for a non-empty local window. "
                "Refusing to prune it; verify the API response or use --allow-empty."
            )

        console.print(
            f"Last.fm snapshot: {expected_count} plays "
            f"({since.isoformat()} to {until.isoformat()}, end exclusive)"
        )
        console.print(
            f"Unchanged: {unchanged}; missing to add: {len(additions)}; "
            f"local-only/duplicate rows to remove: {len(removals)}"
        )
        if preserved:
            console.print(f"Local-only rows preserved by --add-only: {preserved}")

        if dry_run:
            console.print("[yellow]Dry run: no database changes made.[/yellow]")
            return

        if not additions and not removals:
            sync_history.record_sync_run(
                db,
                source=auth_data.get("lastfm_network", "lastfm"),
                operation="reconcile",
                started_at=sync_started_at,
                completed_at=sync_history.utc_now(),
                since=since,
                until=until,
                until_exclusive=True,
                expected_count=expected_count,
                fetched_count=expected_count,
                added_count=0,
                removed_count=0,
                unchanged_count=unchanged,
                preserved_count=preserved,
            )
            console.print("[green]Already reconciled.[/green]")
            return

        with db.conn:
            for row in removals:
                db.conn.execute(
                    "DELETE FROM plays WHERE timestamp = ? AND track_id = ?",
                    (row[0], row[1]),
                )
            for row in additions:
                lastfm.save_artist(db, row["artist"])
                lastfm.save_album(db, row["album"])
                lastfm.save_track(db, row["track"])
                lastfm.save_play(db, row["play"])

        with db.conn:
            # sqlite-utils commits standalone writes; start the transaction
            # explicitly so a failed rebuild cannot leave the index empty.
            db.conn.execute("BEGIN")
            lastfm.setup_fts5(db)
            lastfm.rebuild_fts5(db)
        sync_history.record_sync_run(
            db,
            source=auth_data.get("lastfm_network", "lastfm"),
            operation="reconcile",
            started_at=sync_started_at,
            completed_at=sync_history.utc_now(),
            since=since,
            until=until,
            until_exclusive=True,
            expected_count=expected_count,
            fetched_count=expected_count,
            added_count=len(additions),
            removed_count=len(removals),
            unchanged_count=unchanged,
            preserved_count=preserved,
        )
        console.print(
            f"[green]Reconciliation complete: added {len(additions)}, "
            f"removed {len(removals)}.[/green]"
        )
    finally:
        db.close()


__all__ = ["reconcile"]
