"""Tests for Last.fm-backed play-window reconciliation."""

import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from scrobbledb import reconcile as reconcile_module
from scrobbledb.cli import cli


SINCE = "2023-06-01T00:00:00+00:00"
UNTIL = "2024-04-01T00:00:00+00:00"


def auth_file(tmp_path):
    path = tmp_path / "auth.json"
    path.write_text(
        json.dumps(
            {
                "lastfm_network": "lastfm",
                "lastfm_api_key": "test-key",
                "lastfm_shared_secret": "test-secret",
                "lastfm_session_key": "test-session",
                "lastfm_username": "listener",
            }
        )
    )
    return path


def database_events(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            """
            SELECT p.timestamp, p.track_id, ar.id, ar.name, al.id, al.title,
                   t.id, t.title
            FROM plays AS p
            JOIN tracks AS t ON t.id = p.track_id
            JOIN albums AS al ON al.id = t.album_id
            JOIN artists AS ar ON ar.id = al.artist_id
            ORDER BY p.timestamp, p.track_id
            """
        ).fetchall()
    finally:
        conn.close()


def source_event(row):
    timestamp, track_id, artist_id, artist, album_id, album, _, title = row
    return {
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": album_id, "title": album, "artist_id": artist_id},
        "track": {"id": track_id, "title": title, "album_id": album_id},
        "play": {
            "track_id": track_id,
            "timestamp": dt.datetime.fromisoformat(timestamp),
        },
    }


def new_event(timestamp, artist_id, artist, album_id, album, track_id, title):
    return {
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": album_id, "title": album, "artist_id": artist_id},
        "track": {"id": track_id, "title": title, "album_id": album_id},
        "play": {
            "track_id": track_id,
            "timestamp": dt.datetime.fromisoformat(timestamp),
        },
    }


def mock_lastfm(monkeypatch, rows, expected_count=None):
    user = object()
    network = Mock()
    network.get_user.return_value = user
    network_factory = Mock(return_value=network)
    count = Mock(return_value=len(rows) if expected_count is None else expected_count)

    def recent_tracks(_user, since, until, cacheable=True):
        assert _user is user
        assert since.tzinfo is not None
        assert until.tzinfo is not None
        assert cacheable is False
        return iter(rows)

    recent = Mock(side_effect=recent_tracks)
    monkeypatch.setattr(reconcile_module.lastfm, "get_network", network_factory)
    monkeypatch.setattr(reconcile_module.lastfm, "recent_tracks_count", count)
    monkeypatch.setattr(reconcile_module.lastfm, "recent_tracks", recent)
    return count, recent


def invoke_reconcile(runner, database, auth, *extra, since=SINCE, until=UNTIL):
    return runner.invoke(
        cli,
        [
            "reconcile",
            "--database",
            str(database),
            "--auth",
            str(auth),
            "--since-date",
            since,
            "--until-date",
            until,
            *extra,
        ],
    )


def test_reconcile_adds_missing_and_prunes_local_only_plays(
    unindexed_db, tmp_path, monkeypatch
):
    local = database_events(unindexed_db)
    assert len(local) == 10
    stale = local[-1]
    remote = [source_event(row) for row in local[:-1]]
    remote.extend(
        [
            new_event(
                "2024-03-26T08:00:00+00:00",
                "artist-new",
                "New Artist",
                "album-new",
                "New Album",
                "track-new",
                "New Track",
            ),
            new_event(
                "2024-03-27T09:00:00+00:00",
                "artist-new-2",
                "Another Artist",
                "album-new-2",
                "Another Album",
                "track-new-2",
                "Another Track",
            ),
        ]
    )
    auth = auth_file(tmp_path)
    count, recent = mock_lastfm(monkeypatch, remote)

    result = invoke_reconcile(CliRunner(), unindexed_db, auth)

    assert result.exit_code == 0, result.output
    assert "missing to add: 2" in result.output
    assert "local-only/duplicate rows to remove: 1" in result.output
    assert count.call_args.kwargs["cacheable"] is False
    assert recent.call_args.kwargs["cacheable"] is False
    rows_after = database_events(unindexed_db)
    assert len(rows_after) == 11
    assert all(row[0:2] != stale[0:2] for row in rows_after)
    assert {row[7] for row in rows_after} >= {"New Track", "Another Track"}
    # Reopen the database to check the newly created index was committed.
    with sqlite3.connect(unindexed_db) as conn:
        indexed = conn.execute(
            "SELECT track_id FROM tracks_fts WHERE tracks_fts MATCH '\"New Track\"'"
        ).fetchall()
        sync_run = conn.execute(
            """
            SELECT operation, expected_count, fetched_count, added_count,
                   removed_count, unchanged_count, changed, complete
            FROM sync_runs ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
    assert indexed == [("track-new",)]
    assert sync_run == ("reconcile", 11, 11, 2, 1, 9, 1, 1)


def test_fractional_bounds_only_prune_inside_the_window(
    populated_db, tmp_path, monkeypatch
):
    prefix = "2024-04-01T00:00:"
    # Include both whole and fractional timestamps immediately around the edges.
    outside = ("00+00:00", "00.499999+00:00", "02.500000+00:00", "02.500001+00:00")
    inside = ("00.500000+00:00", "02+00:00", "02.499999+00:00")
    with sqlite3.connect(populated_db) as conn:
        conn.executemany(
            "INSERT INTO plays (timestamp, track_id) VALUES (?, 't1')",
            [(prefix + suffix,) for suffix in outside + inside],
        )
    remote = next(
        row for row in database_events(populated_db) if row[0] == prefix + inside[1]
    )
    count, recent = mock_lastfm(monkeypatch, [source_event(remote)])

    result = invoke_reconcile(
        CliRunner(), populated_db, auth_file(tmp_path),
        since=prefix + "00.500000+00:00",
        until=prefix + "02.500000+00:00",
    )

    assert result.exit_code == 0, result.output
    for api_call in (count, recent):
        assert api_call.call_args.args[1:] == (
            dt.datetime(2024, 4, 1, 0, 0, 1, tzinfo=dt.UTC),
            dt.datetime(2024, 4, 1, 0, 0, 2, tzinfo=dt.UTC),
        )
    assert {
        row[0] for row in database_events(populated_db) if row[0].startswith(prefix)
    } == {prefix + suffix for suffix in (*outside, inside[1])}


def test_failed_fts_rebuild_preserves_previous_index(populated_db, tmp_path, monkeypatch):
    local = database_events(populated_db)
    mock_lastfm(monkeypatch, [source_event(row) for row in local[:-1]])

    def indexed_tracks():
        with sqlite3.connect(populated_db) as conn:
            return conn.execute("SELECT track_id FROM tracks_fts ORDER BY track_id").fetchall()

    original_index = indexed_tracks()
    assert original_index

    def fail_after_clearing_index(db):
        db.execute("DELETE FROM tracks_fts")
        raise sqlite3.OperationalError("rebuild interrupted")

    monkeypatch.setattr(reconcile_module.lastfm, "rebuild_fts5", fail_after_clearing_index)
    result = invoke_reconcile(CliRunner(), populated_db, auth_file(tmp_path))

    assert isinstance(result.exception, sqlite3.OperationalError)
    assert indexed_tracks() == original_index
    with sqlite3.connect(populated_db) as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_runs'"
        ).fetchone() is None


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="requires a POSIX host timezone")
def test_naive_parsed_bound_uses_host_timezone(monkeypatch):
    wall_time = dt.datetime(2026, 11, 15, 3)
    monkeypatch.setattr(reconcile_module, "parse_relative_time", Mock(return_value=wall_time))
    try:
        with monkeypatch.context() as local:
            local.setenv("TZ", "America/New_York")
            time.tzset()
            assert reconcile_module._parse_bound("end", "1 hour ago") == dt.datetime(
                2026, 11, 15, 8, tzinfo=dt.UTC
            )
            assert reconcile_module._event_timestamp(wall_time) == int(
                wall_time.replace(tzinfo=dt.UTC).timestamp()
            )
    finally:
        time.tzset()


def test_weekly_cron_uses_target_midnights_own_offset(tmp_path, monkeypatch):
    date = shutil.which("date")
    if not date or subprocess.run([date, "--version"], capture_output=True).returncode:
        pytest.skip("weekly wrapper requires GNU date")
    fake_date = tmp_path / "date"
    fake_date.write_text(
        '#!/bin/sh\n'
        'case "$1" in\n'
        '  -d) if [ "$2" = "14 days ago" ]; then\n'
        '        shift 2; set -- -d "$FROZEN_NOW 14 days ago" "$@"\n'
        '      fi ;;\n'
        '  *) set -- -d "$FROZEN_NOW" "$@" ;;\n'
        'esac\n'
        'exec "$REAL_DATE" "$@"\n'
    )
    fake_uv = tmp_path / "uv"
    fake_uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    for executable in (fake_date, fake_uv):
        executable.chmod(0o755)
    monkeypatch.setenv("FROZEN_NOW", "2026-11-15 03:00:00")
    monkeypatch.setenv("REAL_DATE", date)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("UV_BIN", str(fake_uv))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    script = Path(__file__).resolve().parents[1] / "scripts/cron/scrobbledb-weekly-reconcile.sh"

    subprocess.run(["sh", str(script)], check=True)

    data_dir = tmp_path / "dev.pirateninja.scrobbledb"
    args = (data_dir / "scrobbledb-cron.log").read_text().splitlines()
    assert args[args.index("--since-date") + 1] == "2026-11-01T00:00:00-04:00"
    assert args[args.index("--until-date") + 1] == "2026-11-15T03:00:00-05:00"


def test_add_only_and_dry_run_preserve_local_only_plays(
    populated_db, tmp_path, monkeypatch
):
    local = database_events(populated_db)
    auth = auth_file(tmp_path)
    remote = [source_event(row) for row in local[:-1]]
    mock_lastfm(monkeypatch, remote)
    runner = CliRunner()

    dry_run = invoke_reconcile(runner, populated_db, auth, "--dry-run")
    assert dry_run.exit_code == 0, dry_run.output
    assert "Dry run: no database changes made." in dry_run.output
    assert len(database_events(populated_db)) == 10
    with sqlite3.connect(populated_db) as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_runs'"
        ).fetchone() is None

    add_only = invoke_reconcile(runner, populated_db, auth, "--add-only")
    assert add_only.exit_code == 0, add_only.output
    assert "Local-only rows preserved by --add-only: 1" in add_only.output
    assert len(database_events(populated_db)) == 10
    with sqlite3.connect(populated_db) as conn:
        run = conn.execute(
            """
            SELECT operation, fetched_count, expected_count, added_count,
                   removed_count, unchanged_count, preserved_count, changed
            FROM sync_runs ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
    assert run == ("reconcile", 9, 9, 0, 0, 9, 1, 0)


def test_reconcile_matches_same_play_when_synthesized_track_id_changed():
    timestamp = dt.datetime.fromisoformat("2024-03-26T08:00:00+00:00")
    remote = new_event(
        timestamp.isoformat(),
        "artist-id",
        "Artist Name",
        "album-id-new",
        "Album",
        "track-id-new",
        "Track",
    )
    local = [
        (
            timestamp.isoformat(),
            "track-id-old",
            "Artist Name",
            "Track",
            "Album",
        )
    ]

    additions, removals, unchanged, preserved = (
        reconcile_module._plan_reconciliation([remote], local, prune=True)
    )

    assert additions == []
    assert removals == []
    assert unchanged == 1
    assert preserved == 0


def test_reconcile_prunes_duplicate_local_ids_for_one_lastfm_play():
    timestamp = dt.datetime.fromisoformat("2024-03-26T08:00:00+00:00")
    remote = new_event(
        timestamp.isoformat(),
        "artist-id",
        "Artist Name",
        "album-id-current",
        "Album",
        "track-id-current",
        "Track",
    )
    local = [
        (timestamp.isoformat(), "track-id-current", "Artist Name", "Track", "Album"),
        (timestamp.isoformat(), "track-id-old", "Artist Name", "Track", "Album"),
    ]

    additions, removals, unchanged, preserved = (
        reconcile_module._plan_reconciliation([remote], local, prune=True)
    )

    assert additions == []
    assert removals == [local[1]]
    assert unchanged == 1
    assert preserved == 0


def test_incomplete_lastfm_snapshot_does_not_mutate_database(
    populated_db, tmp_path, monkeypatch
):
    local = database_events(populated_db)
    remote = [source_event(row) for row in local[:-1]]
    auth = auth_file(tmp_path)
    mock_lastfm(monkeypatch, remote, expected_count=len(remote) + 1)

    result = invoke_reconcile(CliRunner(), populated_db, auth)

    assert result.exit_code != 0
    assert "no database changes were made" in result.output
    assert len(database_events(populated_db)) == 10


def test_empty_api_snapshot_wont_prune_without_explicit_confirmation(
    populated_db, tmp_path, monkeypatch
):
    auth = auth_file(tmp_path)
    mock_lastfm(monkeypatch, [])

    result = invoke_reconcile(CliRunner(), populated_db, auth)

    assert result.exit_code != 0
    assert "Refusing to prune" in result.output
    assert len(database_events(populated_db)) == 10
