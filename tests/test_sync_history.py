"""Tests for sync-run recording from the production CLI."""

import datetime as dt
import json
import sqlite3
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from scrobbledb.cli import cli


def source_event(timestamp, artist_id, artist, album_id, album, track_id, track):
    played_at = dt.datetime.fromisoformat(timestamp)
    return {
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": album_id, "title": album, "artist_id": artist_id},
        "track": {"id": track_id, "title": track, "album_id": album_id},
        "play": {"track_id": track_id, "timestamp": played_at},
    }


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


def source_from_first_local_play(database):
    conn = sqlite3.connect(database)
    try:
        row = conn.execute(
            """
            SELECT p.timestamp, ar.id, ar.name, al.id, al.title,
                   t.id, t.title
            FROM plays AS p
            JOIN tracks AS t ON t.id = p.track_id
            JOIN albums AS al ON al.id = t.album_id
            JOIN artists AS ar ON ar.id = al.artist_id
            ORDER BY p.timestamp
            LIMIT 1
            """
        ).fetchone()
    finally:
        conn.close()
    timestamp, artist_id, artist, album_id, album, track_id, track = row
    return source_event(
        timestamp, artist_id, artist, album_id, album, track_id, track
    )


def patch_lastfm(monkeypatch, rows, expected_count=None):
    user = object()
    network = Mock()
    network.get_user.return_value = user
    monkeypatch.setattr("scrobbledb.lastfm.get_network", Mock(return_value=network))
    monkeypatch.setattr(
        "scrobbledb.lastfm.recent_tracks_count",
        Mock(return_value=len(rows) if expected_count is None else expected_count),
    )

    def recent_tracks(_user, _since, _until, cacheable=True, **_kwargs):
        assert _user is user
        return iter(rows)

    recent = Mock(side_effect=recent_tracks)
    monkeypatch.setattr("scrobbledb.lastfm.recent_tracks", recent)
    return recent


def run_ingest(runner, database, auth, tmp_path, *flags):
    return runner.invoke(
        cli,
        [
            "ingest",
            str(database),
            "--auth",
            str(auth),
            "--since-date",
            "2023-06-01T00:00:00+00:00",
            "--until-date",
            "2025-01-01T00:00:00+00:00",
            "--no-cache",
            *flags,
        ],
    )


@pytest.mark.parametrize("ingest_flags", [(), ("--no-batch",)])
def test_ingest_records_actual_new_and_unchanged_play_counts(
    populated_db, tmp_path, monkeypatch, ingest_flags
):
    existing = source_from_first_local_play(populated_db)
    new = source_event(
        "2024-03-26T08:00:00+00:00",
        "artist-new",
        "New Artist",
        "album-new",
        "New Album",
        "track-new",
        "New Track",
    )
    # A repeated API row with the same database key is fetched but only the
    # first insert changes the plays table.
    remote_rows = [existing, new, new]
    recent = patch_lastfm(monkeypatch, remote_rows)
    auth = auth_file(tmp_path)
    runner = CliRunner()

    first = run_ingest(runner, populated_db, auth, tmp_path, *ingest_flags)
    assert first.exit_code == 0, first.output
    assert recent.call_args.kwargs["cacheable"] is False

    db = sqlite3.connect(populated_db)
    try:
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_runs'"
        ).fetchone()
        assert table is not None, first.output
        runs = db.execute(
            """
            SELECT source, operation, fetched_count, expected_count,
                   added_count, removed_count, unchanged_count,
                   complete, changed
            FROM sync_runs ORDER BY id
            """
        ).fetchall()
    finally:
        db.close()

    assert runs == [("lastfm", "ingest", 3, 3, 1, 0, 2, 1, 1)]

    # Replaying the same snapshot is a successful sync, but a no-op.
    second = run_ingest(runner, populated_db, auth, tmp_path, *ingest_flags)
    assert second.exit_code == 0, second.output
    db = sqlite3.connect(populated_db)
    try:
        latest = db.execute(
            """
            SELECT fetched_count, expected_count, added_count,
                   unchanged_count, complete, changed
            FROM sync_runs ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
    finally:
        db.close()
    assert latest == (3, 3, 0, 3, 1, 0)


def test_dry_run_does_not_create_or_record_sync_history(
    populated_db, tmp_path, monkeypatch
):
    remote = [source_from_first_local_play(populated_db)]
    patch_lastfm(monkeypatch, remote)

    result = run_ingest(
        CliRunner(), populated_db, auth_file(tmp_path), tmp_path, "--dry-run"
    )
    assert result.exit_code == 0, result.output
    db = sqlite3.connect(populated_db)
    try:
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_runs'"
        ).fetchone()
    finally:
        db.close()
    assert table is None


@pytest.mark.parametrize("ingest_flags", [(), ("--no-batch",)])
def test_first_ingest_creates_the_sync_table(tmp_path, monkeypatch, ingest_flags):
    database = tmp_path / "first-ingest.db"
    sqlite3.connect(database).close()
    patch_lastfm(
        monkeypatch,
        [
            source_event(
                "2024-03-26T08:00:00+00:00",
                "artist",
                "Artist",
                "album",
                "Album",
                "track",
                "Track",
            )
        ],
    )

    result = run_ingest(
        CliRunner(), database, auth_file(tmp_path), tmp_path, *ingest_flags
    )

    assert result.exit_code == 0, result.output
    conn = sqlite3.connect(database)
    try:
        plays = conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0]
        run = conn.execute(
            "SELECT fetched_count, added_count, complete FROM sync_runs"
        ).fetchone()
    finally:
        conn.close()
    assert plays == 1
    assert run == (1, 1, 1)


def test_incomplete_ingest_is_not_recorded(populated_db, tmp_path, monkeypatch):
    remote = [
        source_from_first_local_play(populated_db),
        source_event(
            "2024-03-26T08:00:00+00:00",
            "late-artist",
            "Late Artist",
            "late-album",
            "Late Album",
            "late-track",
            "Late Track",
        ),
    ]
    patch_lastfm(monkeypatch, remote, expected_count=3)

    result = run_ingest(
        CliRunner(), populated_db, auth_file(tmp_path), tmp_path
    )
    assert result.exit_code == 0, result.output
    assert "Sync history not recorded" in result.output
    db = sqlite3.connect(populated_db)
    try:
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_runs'"
        ).fetchone()
    finally:
        db.close()
    assert table is None
    db = sqlite3.connect(populated_db)
    try:
        play_count = db.execute("SELECT COUNT(*) FROM plays").fetchone()[0]
        late_play = db.execute(
            """
            SELECT 1 FROM plays
            JOIN tracks ON tracks.id = plays.track_id
            WHERE tracks.id = 'late-track'
            """
        ).fetchone()
    finally:
        db.close()
    assert play_count == 11
    assert late_play is not None
