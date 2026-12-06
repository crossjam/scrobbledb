"""Tests for Last.fm-backed play-window reconciliation."""

import datetime as dt
import json
import sqlite3
from unittest.mock import Mock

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


def invoke_reconcile(runner, database, auth, *extra):
    return runner.invoke(
        cli,
        [
            "reconcile",
            "--database",
            str(database),
            "--auth",
            str(auth),
            "--since-date",
            SINCE,
            "--until-date",
            UNTIL,
            *extra,
        ],
    )


def test_reconcile_adds_missing_and_prunes_local_only_plays(
    populated_db, tmp_path, monkeypatch
):
    local = database_events(populated_db)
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

    result = invoke_reconcile(CliRunner(), populated_db, auth)

    assert result.exit_code == 0, result.output
    assert "missing to add: 2" in result.output
    assert "local-only/duplicate rows to remove: 1" in result.output
    assert count.call_args.kwargs["cacheable"] is False
    assert recent.call_args.kwargs["cacheable"] is False
    rows_after = database_events(populated_db)
    assert len(rows_after) == 11
    assert all(row[0:2] != stale[0:2] for row in rows_after)
    assert {row[7] for row in rows_after} >= {"New Track", "Another Track"}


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

    add_only = invoke_reconcile(runner, populated_db, auth, "--add-only")
    assert add_only.exit_code == 0, add_only.output
    assert "Local-only rows preserved by --add-only: 1" in add_only.output
    assert len(database_events(populated_db)) == 10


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
