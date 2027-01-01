"""Tests for the read-only This Day in Scrobbles web app."""

import shutil
import sqlite3
import subprocess
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from scrobbledb.this_day import (
    _connect_readonly,
    _utc_bounds,
    _years_ago,
    create_app,
)


def test_years_ago_clamps_leap_day():
    leap_day = date(2024, 2, 29)

    assert _years_ago(leap_day, 1) == date(2023, 2, 28)
    assert _years_ago(leap_day, 4) == date(2020, 2, 29)
    assert _years_ago(leap_day, 5) == date(2019, 2, 28)


def test_utc_bounds_follow_local_dst_day_length():
    # Los Angeles moved from PST to PDT on this date: local midnight-to-midnight
    # spans 23 hours, rather than assuming every day is 24 hours.
    assert _utc_bounds(date(2025, 3, 9), ZoneInfo("America/Los_Angeles")) == (
        "2025-03-09T08:00:00+00:00",
        "2025-03-10T07:00:00+00:00",
    )


@pytest.fixture
def comparison_db(populated_db):
    """Fixture data plus scrobbles at and around the three local-day bounds."""
    additions = [
        # The selected comparison date is June 15 in America/Los_Angeles.
        ("2026-06-15T07:00:00+00:00", "t1"),  # selected day, local midnight
        ("2026-06-16T06:00:00+00:00", "t2"),  # selected day, local 23:00
        ("2025-06-15T06:59:59+00:00", "t3"),  # local June 14, excluded
        ("2025-06-15T07:00:00+00:00", "t1"),  # local midnight, included
        ("2025-06-15T07:00:00", "t4"),  # naive timestamp, assumed UTC
        ("2025-06-15T12:00:00+05:00", "t5"),  # same instant, non-UTC offset
        ("2025-06-16T06:59:59+00:00", "t2"),  # local 23:59:59, included
        ("2025-06-16T07:00:00+00:00", "t3"),  # next local midnight, excluded
        ("2021-06-15T07:00:00+00:00", "t4"),
        ("2016-06-15T07:00:00+00:00", "t5"),
    ]
    with sqlite3.connect(populated_db) as conn:
        conn.executemany(
            "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)", additions
        )
    return populated_db


def test_api_summarizes_one_five_and_ten_years_ago_local_days(comparison_db):
    before = comparison_db.read_bytes()
    client = TestClient(create_app(comparison_db))
    response = client.get(
        "/api/this-day",
        params={"date": "2026-06-15", "timezone": "America/Los_Angeles"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["selected_date"] == "2026-06-15"
    assert data["timezone"] == "America/Los_Angeles"
    assert [
        (item["years_ago"], item["date"], item["scrobbles"])
        for item in data["comparisons"]
    ] == [
        (0, "2026-06-15", 2),
        (1, "2025-06-15", 4),
        (5, "2021-06-15", 1),
        (10, "2016-06-15", 1),
    ]

    current_day = data["comparisons"][0]
    assert current_day["scrobbles"] == 2
    assert current_day["unique_tracks"] == 2

    one_year = data["comparisons"][1]
    assert (one_year["unique_artists"], one_year["unique_albums"]) == (2, 2)
    assert one_year["unique_tracks"] == 4
    assert one_year["top_artists"] == [
        {"artist": "Artist One", "plays": 2},
        {"artist": "Artist Two", "plays": 2},
    ]
    assert one_year["hourly_scrobbles"][0] == 3
    assert one_year["hourly_scrobbles"][23] == 1
    assert one_year["first_scrobble"].startswith("2025-06-15T00:00:00")
    assert one_year["last_scrobble"].startswith("2025-06-15T23:59:59")
    assert comparison_db.read_bytes() == before


def test_month_api_counts_local_days_across_dst_and_month_boundaries(populated_db):
    additions = [
        ("2025-03-01T07:59:59+00:00", "t1"),  # February locally
        ("2025-03-01T08:00:00+00:00", "t1"),  # March 1 local midnight
        ("2025-03-10T06:59:59+00:00", "t2"),  # March 9, 23:59:59 PDT
        ("2025-03-10T07:00:00+00:00", "t3"),  # March 10 local midnight
        ("2025-04-01T06:59:59+00:00", "t4"),  # March 31, 23:59:59 PDT
        ("2025-04-01T07:00:00+00:00", "t5"),  # April locally
        ("2025-03-01T12:00:00+05:00", "t1"),  # February locally, offset timestamp
    ]
    with sqlite3.connect(populated_db) as conn:
        conn.executemany(
            "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)", additions
        )

    response = TestClient(create_app(populated_db)).get(
        "/api/month",
        params={"year": 2025, "month": 3, "timezone": "America/Los_Angeles"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["timezone"] == "America/Los_Angeles"
    assert data["year"] == 2025
    assert data["month"] == 3
    assert len(data["days"]) == 31
    assert [day for day, count in enumerate(data["days"], start=1) if count] == [
        1,
        9,
        10,
        31,
    ]
    assert data["total"] == 4
    assert data["days_played"] == 4
    assert len(data["year_days"]) == 365
    assert sum(data["year_days"]) == 7
    assert [index for index, count in enumerate(data["year_days"]) if count] == [
        58,
        59,
        67,
        68,
        89,
        90,
    ]
    assert data["year_days"][58] == 2

    leap_year = TestClient(create_app(populated_db)).get(
        "/api/month",
        params={"year": 2024, "month": 3, "timezone": "UTC"},
    )
    assert leap_year.status_code == 200
    assert len(leap_year.json()["year_days"]) == 366
    assert sum(leap_year.json()["year_days"]) == 6


def test_month_api_rejects_invalid_month_timezone_and_malformed_timestamp(
    comparison_db,
):
    client = TestClient(create_app(comparison_db))
    invalid_month = client.get(
        "/api/month", params={"year": 2025, "month": 13, "timezone": "UTC"}
    )
    invalid_timezone = client.get(
        "/api/month",
        params={"year": 2025, "month": 3, "timezone": "Mars/Olympus_Mons"},
    )
    with sqlite3.connect(comparison_db) as conn:
        conn.execute(
            "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)",
            ("2025-03-15Tnot-a-timestamp", "t1"),
        )
    malformed = client.get(
        "/api/month",
        params={"year": 2025, "month": 3, "timezone": "UTC"},
    )

    assert invalid_month.status_code == 422
    assert invalid_timezone.status_code == 422
    assert malformed.status_code == 503
    assert malformed.json()["detail"] == "Database contains a malformed scrobble timestamp."


def test_api_whoami_requires_and_returns_exe_dev_proxy_identity(comparison_db):
    client = TestClient(create_app(comparison_db))

    unauthenticated = client.get("/api/whoami")
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["cache-control"] == "private, no-store"

    response = client.get(
        "/api/whoami",
        headers={
            "X-ExeDev-UserID": "user-123",
            "X-ExeDev-Email": "reader@example.test",
        },
    )
    assert response.status_code == 200
    assert response.json() == {
        "user_id": "user-123",
        "email": "reader@example.test",
    }
    assert response.headers["cache-control"] == "private, no-store"


def test_day_detail_lists_local_scrobbles_and_splits_sessions(comparison_db):
    response = TestClient(create_app(comparison_db)).get(
        "/api/day",
        params={
            "date": "2025-06-15",
            "timezone": "America/Los_Angeles",
            "gap_minutes": 30,
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["play_count"] == 4
    assert [session["play_count"] for session in data["sessions"]] == [3, 1]
    assert data["sessions"][0]["plays"][0]["timestamp"].endswith("-07:00")
    assert data["sessions"][0]["plays"][0]["artist"]
    assert data["sessions"][0]["plays"][0]["track"]
    assert data["sessions"][0]["plays"][0]["album"]
    assert data["sessions"][1]["plays"][0]["timestamp"].startswith(
        "2025-06-15T23:59:59"
    )


def test_day_detail_flags_named_and_sequence_mix_candidates(comparison_db):
    with sqlite3.connect(comparison_db) as conn:
        for group, start, album_template, track_template in (
            (
                "named",
                datetime(2025, 6, 15, 8, tzinfo=timezone.utc),
                "Essential Mix 2025",
                "Named track {}",
            ),
            (
                "varied",
                datetime(2025, 6, 15, 10, tzinfo=timezone.utc),
                "Album {}",
                "Varied track {}",
            ),
        ):
            for index in range(10):
                artist_id = f"{group}-artist-{index}"
                album_id = f"{group}-album-{index}"
                track_id = f"{group}-track-{index}"
                conn.execute(
                    "INSERT INTO artists (id, name) VALUES (?, ?)",
                    (artist_id, f"{group} artist {index}"),
                )
                conn.execute(
                    "INSERT INTO albums (id, title, artist_id) VALUES (?, ?, ?)",
                    (album_id, album_template.format(index), artist_id),
                )
                conn.execute(
                    "INSERT INTO tracks (id, album_id, title) VALUES (?, ?, ?)",
                    (track_id, album_id, track_template.format(index)),
                )
                conn.execute(
                    "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)",
                    (
                        (start + timedelta(minutes=4 * index)).isoformat(),
                        track_id,
                    ),
                )

    response = TestClient(create_app(comparison_db)).get(
        "/api/day",
        params={
            "date": "2025-06-15",
            "timezone": "America/Los_Angeles",
            "gap_minutes": 30,
        },
    )

    assert response.status_code == 200
    candidates = [
        session for session in response.json()["sessions"] if session["possible_mix"]
    ]
    assert len(candidates) == 2
    named, varied = candidates
    assert named["mix_clusters"][0]["name"] == "Essential Mix 2025"
    assert named["mix_clusters"][0]["play_count"] == 10
    assert named["mix_clusters"][0]["known_track_count"] == 10
    assert named["high_confidence_mix"] is True
    assert named["mix_clusters"][0]["mix_confidence"] == "high"
    assert named["mix_clusters"][0]["possible_complete_album"] is False
    assert varied["mix_clusters"] == []
    assert varied["high_confidence_mix"] is False
    assert any(signal["kind"] == "sequence" for signal in varied["mix_signals"])


def test_id_track_cluster_is_classified_as_high_confidence_mix(comparison_db):
    with sqlite3.connect(comparison_db) as conn:
        start = datetime(2025, 6, 15, 12, tzinfo=timezone.utc)
        for index in range(8):
            artist_id = f"id-set-artist-{index}"
            album_id = f"id-set-album-{index}"
            track_id = f"id-set-track-{index}"
            conn.execute(
                "INSERT INTO artists (id, name) VALUES (?, ?)",
                (artist_id, f"ID set artist {index}"),
            )
            conn.execute(
                "INSERT INTO albums (id, title, artist_id) VALUES (?, ?, ?)",
                (album_id, "Untitled Compilation", artist_id),
            )
            track_title = (
                f"ID{index + 1} (from the set) [Mixed]"
                if index < 2
                else f"Track {index}"
            )
            conn.execute(
                "INSERT INTO tracks (id, album_id, title) VALUES (?, ?, ?)",
                (track_id, album_id, track_title),
            )
            conn.execute(
                "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)",
                ((start + timedelta(minutes=4 * index)).isoformat(), track_id),
            )

    response = TestClient(create_app(comparison_db)).get(
        "/api/day",
        params={
            "date": "2025-06-15",
            "timezone": "America/Los_Angeles",
            "gap_minutes": 30,
        },
    )

    assert response.status_code == 200
    session = next(
        session
        for session in response.json()["sessions"]
        if any(cluster["name"] == "Untitled Compilation" for cluster in session["mix_clusters"])
    )
    cluster = next(
        cluster
        for cluster in session["mix_clusters"]
        if cluster["name"] == "Untitled Compilation"
    )
    assert session["high_confidence_mix"] is True
    assert cluster["id_track_count"] == 2
    assert cluster["mix_confidence"] == "high"
    assert "ID-style tracks" in cluster["mix_evidence"]
    assert cluster["possible_complete_album"] is False
    assert all(
        album["name"] != "Untitled Compilation"
        for album in session["album_clusters"]
    )


def test_track_mix_subset_preserves_same_album_remainder(comparison_db):
    with sqlite3.connect(comparison_db) as conn:
        start = datetime(2025, 6, 15, 14, tzinfo=timezone.utc)
        for index, title in enumerate(("DJ Set", "DJ Set", "Regular track", "Another track")):
            artist_id = f"subset-artist-{index}"
            album_id = f"subset-album-{index}"
            track_id = f"subset-track-{index}"
            conn.execute(
                "INSERT INTO artists (id, name) VALUES (?, ?)",
                (artist_id, f"subset artist {index}"),
            )
            conn.execute(
                "INSERT INTO albums (id, title, artist_id) VALUES (?, ?, ?)",
                (album_id, "Shared Album", artist_id),
            )
            conn.execute(
                "INSERT INTO tracks (id, album_id, title) VALUES (?, ?, ?)",
                (track_id, album_id, title),
            )
            conn.execute(
                "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)",
                ((start + timedelta(minutes=4 * index)).isoformat(), track_id),
            )

    response = TestClient(create_app(comparison_db)).get(
        "/api/day",
        params={
            "date": "2025-06-15",
            "timezone": "America/Los_Angeles",
            "gap_minutes": 30,
        },
    )

    assert response.status_code == 200
    session = next(
        session
        for session in response.json()["sessions"]
        if any(cluster["name"] == "DJ Set" for cluster in session["mix_clusters"])
    )
    assert any(
        cluster["name"] == "DJ Set" and cluster["play_count"] == 2
        for cluster in session["mix_clusters"]
    )
    album = next(
        cluster
        for cluster in session["album_clusters"]
        if cluster["name"] == "Shared Album"
    )
    assert album["play_count"] == 2
    assert album["possible_complete_album"] is False


def test_ordinary_id_wording_is_not_a_mix(comparison_db):
    with sqlite3.connect(comparison_db) as conn:
        start = datetime(2025, 6, 15, 16, tzinfo=timezone.utc)
        titles = ("ID card", "ID track", "Regular one", "Regular two", "Regular three")
        for index, title in enumerate(titles):
            artist_id = f"ordinary-id-artist-{index}"
            album_id = f"ordinary-id-album-{index}"
            track_id = f"ordinary-id-track-{index}"
            conn.execute(
                "INSERT INTO artists (id, name) VALUES (?, ?)",
                (artist_id, f"ordinary ID artist {index}"),
            )
            conn.execute(
                "INSERT INTO albums (id, title, artist_id) VALUES (?, ?, ?)",
                (album_id, "Ordinary ID Album", artist_id),
            )
            conn.execute(
                "INSERT INTO tracks (id, album_id, title) VALUES (?, ?, ?)",
                (track_id, album_id, title),
            )
            conn.execute(
                "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)",
                ((start + timedelta(minutes=4 * index)).isoformat(), track_id),
            )

    response = TestClient(create_app(comparison_db)).get(
        "/api/day",
        params={
            "date": "2025-06-15",
            "timezone": "America/Los_Angeles",
            "gap_minutes": 30,
        },
    )

    assert response.status_code == 200
    session = next(
        session
        for session in response.json()["sessions"]
        if any(cluster["name"] == "Ordinary ID Album" for cluster in session["album_clusters"])
    )
    assert session["high_confidence_mix"] is False
    assert not any(
        cluster["name"] == "Ordinary ID Album" for cluster in session["mix_clusters"]
    )
    album = next(
        cluster
        for cluster in session["album_clusters"]
        if cluster["name"] == "Ordinary ID Album"
    )
    assert album["id_track_count"] == 0
    assert album["possible_complete_album"] is True


def test_day_detail_groups_album_runs_and_flags_local_completeness(comparison_db):
    with sqlite3.connect(comparison_db) as conn:
        for title, prefix, start, played_count in (
            (
                "Complete Test Album",
                "complete",
                datetime(2025, 6, 15, 8, tzinfo=timezone.utc),
                4,
            ),
            (
                "Partial Test Album",
                "partial",
                datetime(2025, 6, 15, 10, tzinfo=timezone.utc),
                3,
            ),
        ):
            artist_id = f"{prefix}-artist"
            album_id = f"{prefix}-album"
            conn.execute(
                "INSERT INTO artists (id, name) VALUES (?, ?)",
                (artist_id, f"{prefix} artist"),
            )
            conn.execute(
                "INSERT INTO albums (id, title, artist_id) VALUES (?, ?, ?)",
                (album_id, title, artist_id),
            )
            for index in range(4):
                track_id = f"{prefix}-track-{index}"
                conn.execute(
                    "INSERT INTO tracks (id, album_id, title) VALUES (?, ?, ?)",
                    (track_id, album_id, f"{prefix} track {index}"),
                )
                if index < played_count:
                    conn.execute(
                        "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)",
                        (
                            (start + timedelta(minutes=5 * index)).isoformat(),
                            track_id,
                        ),
                    )

    response = TestClient(create_app(comparison_db)).get(
        "/api/day",
        params={
            "date": "2025-06-15",
            "timezone": "America/Los_Angeles",
            "gap_minutes": 30,
        },
    )

    assert response.status_code == 200
    clusters = [
        cluster
        for session in response.json()["sessions"]
        for cluster in session["album_clusters"]
    ]
    complete = next(
        cluster for cluster in clusters if cluster["name"] == "Complete Test Album"
    )
    partial = next(
        cluster for cluster in clusters if cluster["name"] == "Partial Test Album"
    )
    assert complete["play_count"] == complete["unique_tracks"] == 4
    assert complete["known_track_count"] == 4
    assert complete["possible_complete_album"] is True
    assert partial["unique_tracks"] == 3
    assert partial["known_track_count"] == 4
    assert partial["possible_complete_album"] is False


def test_api_reports_malformed_nearby_timestamp_as_service_error(comparison_db):
    with sqlite3.connect(comparison_db) as conn:
        conn.execute(
            "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)",
            ("2025-06-15Tnot-a-timestamp", "t1"),
        )

    client = TestClient(create_app(comparison_db))
    params = {"date": "2026-06-15", "timezone": "America/Los_Angeles"}
    response = client.get(
        "/api/this-day",
        params=params,
    )
    details_response = client.get(
        "/api/day",
        params={"date": "2025-06-15", "timezone": "America/Los_Angeles"},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Database contains a malformed scrobble timestamp."
    assert details_response.status_code == 503
    assert details_response.json()["detail"] == response.json()["detail"]


def test_database_connection_rejects_writes(comparison_db):
    conn = _connect_readonly(comparison_db)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM plays")
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("params", "detail"),
    [
        (
            {"date": "2026-06-15", "timezone": "Mars/Olympus_Mons"},
            "Unknown IANA timezone.",
        ),
        (
            {"date": "0011-06-15", "timezone": "UTC"},
            "Date must be in year 12 or later.",
        ),
    ],
)
def test_api_rejects_invalid_timezone_or_unrepresentable_year(
    comparison_db, params, detail
):
    response = TestClient(create_app(comparison_db)).get(
        "/api/this-day", params=params
    )

    assert response.status_code == 422
    assert response.json()["detail"] == detail


def test_api_rejects_invalid_date(comparison_db):
    response = TestClient(create_app(comparison_db)).get(
        "/api/this-day", params={"date": "not-a-date", "timezone": "UTC"}
    )

    assert response.status_code == 422


def test_api_rejects_maximum_date_without_server_error(comparison_db):
    client = TestClient(create_app(comparison_db))
    params = {"date": "9999-12-31", "timezone": "UTC"}

    comparison_response = client.get("/api/this-day", params=params)
    detail_response = client.get("/api/day", params=params)

    assert comparison_response.status_code == 422
    assert detail_response.status_code == 422
    assert comparison_response.json()["detail"] == (
        "Date must be earlier than 9999-12-31."
    )
    assert detail_response.json()["detail"] == comparison_response.json()["detail"]


@pytest.mark.parametrize(
    ("day", "timezone_name"),
    [
        ("9999-12-30", "UTC"),
        ("9999-12-30", "Etc/GMT+12"),
        ("9999-12-29", "Etc/GMT+12"),
        ("9999-12-30", "Pacific/Kiritimati"),
    ],
)
def test_near_maximum_dates_do_not_overflow(comparison_db, day, timezone_name):
    client = TestClient(create_app(comparison_db))
    params = {"date": day, "timezone": timezone_name}

    comparison_response = client.get("/api/this-day", params=params)
    detail_response = client.get("/api/day", params=params)

    assert comparison_response.status_code == 200
    assert detail_response.status_code == 200


def test_day_detail_validates_session_gap(comparison_db):
    response = TestClient(create_app(comparison_db)).get(
        "/api/day",
        params={
            "date": "2025-06-15",
            "timezone": "America/Los_Angeles",
            "gap_minutes": 181,
        },
    )

    assert response.status_code == 422


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for SPA behavior tests")
def test_spa_loads_current_details_and_ignores_stale_selection(comparison_db):
    page = TestClient(create_app(comparison_db)).get("/")
    assert page.status_code == 200
    start = page.text.index("    function createDayLoader")
    end = page.text.index("    const zone =", start)
    loader = page.text[start:end]
    script = f"""
const zone = "UTC";
{loader}
const pending = new Map();
const summaries = [];
const details = [];
function request(path, params) {{
  const key = `${{path}}:${{params.date}}`;
  return new Promise((resolve, reject) => pending.set(key, {{resolve, reject}}));
}}
function response(value) {{ return Promise.resolve(value); }}
const load = createDayLoader(request);
const handlers = {{
  start() {{}},
  summary(data) {{ summaries.push(data.selected); }},
  detailStart() {{}},
  details(data) {{ details.push(data.selected); }},
  error(error) {{ throw error; }},
  complete() {{}},
}};
const first = load("2026-06-15", "30", handlers);
const second = load("2026-06-16", "30", handlers);
pending.get("this-day:2026-06-16").resolve({{selected: "2026-06-16", comparisons: [{{years_ago: 0, date: "2026-06-16"}}]}});
await Promise.resolve();
pending.get("day:2026-06-16").resolve({{selected: "2026-06-16", rendered: true}});
pending.get("this-day:2026-06-15").resolve({{selected: "2026-06-15", comparisons: [{{years_ago: 0, date: "2026-06-15"}}]}});
await Promise.all([first, second]);
if (JSON.stringify(summaries) !== JSON.stringify(["2026-06-16"])) throw new Error(JSON.stringify(summaries));
if (JSON.stringify(details) !== JSON.stringify(["2026-06-16"])) throw new Error(JSON.stringify(details));
"""
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for SPA behavior tests")
def test_spa_detail_failures_and_manual_requests_ignore_automatic_response(comparison_db):
    page = TestClient(create_app(comparison_db)).get("/")
    assert page.status_code == 200
    start = page.text.index("    function createDayLoader")
    end = page.text.index("    const zone =", start)
    loader = page.text[start:end]
    script = f"""
const zone = "UTC";
{loader}
const detailState = {{id: 0}};
const pending = new Map();
function request(path, params) {{
  const key = `${{path}}:${{params.date}}:${{pending.size}}`;
  return new Promise((resolve, reject) => pending.set(key, {{resolve, reject}}));
}}
const events = [];
const handlers = {{
  start() {{}},
  summary() {{}},
  detailStart() {{}},
  details() {{ events.push("details"); }},
  detailError(error) {{ events.push(`error:${{error.message}}`); }},
  error(error) {{ throw error; }},
  complete() {{}},
}};
const load = createDayLoader(request, detailState);
const automatic = load("2026-06-15", "30", handlers);
pending.get("this-day:2026-06-15:0").resolve({{comparisons: [{{years_ago: 0, date: "2026-06-15"}}]}});
await Promise.resolve();
const oldDetail = pending.get("day:2026-06-15:1");
detailState.id += 1;
oldDetail.resolve({{selected: "old"}});
await automatic;
if (events.length) throw new Error(JSON.stringify(events));
const failing = load("2026-06-16", "30", handlers);
pending.get("this-day:2026-06-16:2").resolve({{comparisons: [{{years_ago: 0, date: "2026-06-16"}}]}});
await Promise.resolve();
pending.get("day:2026-06-16:3").reject(new Error("detail unavailable"));
await failing;
if (JSON.stringify(events) !== JSON.stringify(["error:detail unavailable"])) throw new Error(JSON.stringify(events));
"""
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for SPA behavior tests")
def test_spa_manual_detail_requests_render_success_and_failure(comparison_db):
    page = TestClient(create_app(comparison_db)).get("/")
    assert page.status_code == 200
    start = page.text.index("    async function loadDayDetails")
    end = page.text.index("    async function requestDayData", start)
    loader = page.text[start:end]
    script = f"""
const zone = "UTC";
const detailRequestState = {{id: 0}};
let openDetailDate = null;
{loader}
class FakeNode {{
  constructor() {{ this.children = []; this.attributes = new Map(); this.hidden = true; }}
  setAttribute(name, value) {{ this.attributes.set(name, value); }}
  replaceChildren(...children) {{ this.children = children; }}
  scrollIntoView() {{}}
}}
const details = new FakeNode();
const detailBody = new FakeNode();
const detailTitle = new FakeNode();
const sessionGap = {{value: "30"}};
const element = (tag, className, text) => {{
  const node = new FakeNode();
  node.tag = tag;
  node.className = className;
  node.textContent = text;
  return node;
}};
function renderSessions(data) {{ detailBody.replaceChildren(element("div", "sessions", data.selected)); }}
const responses = [
  {{ok: true, json: async () => ({{selected: "2026-06-15"}})}},
  {{ok: false, json: async () => ({{detail: "detail unavailable"}})}},
];
let fetchCount = 0;
globalThis.fetch = async () => responses[fetchCount++];
await loadDayDetails("2026-06-15", false);
if (detailBody.children[0].textContent !== "2026-06-15") throw new Error("successful manual request did not render");
if (details.attributes.get("aria-busy") !== "false") throw new Error("success remained busy");
await loadDayDetails("2026-06-16", false);
if (detailBody.children[0].textContent !== "detail unavailable") throw new Error("failed manual request did not render error");
if (details.attributes.get("aria-busy") !== "false") throw new Error("failure remained busy");
"""
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for SPA behavior tests")
def test_spa_today_button_selects_today_and_reloads(comparison_db):
    page = TestClient(create_app(comparison_db)).get("/")
    assert page.status_code == 200
    binding_start = page.text.index("    function bindTodayButton")
    binding_end = page.text.index("    let openDetailDate", binding_start)
    binding = page.text[binding_start:binding_end]
    registration_start = page.text.index(
        "    bindTodayButton(input, todayButton, localToday, () => {"
    )
    registration_end = page.text.index(
        '    document.querySelectorAll("[data-date-unit]")', registration_start
    )
    registration = page.text[registration_start:registration_end]
    script = f"""
{binding}
class FakeTarget {{
  constructor() {{ this.listeners = new Map(); this.value = ""; }}
  addEventListener(type, listener) {{ this.listeners.set(type, listener); }}
  dispatchEvent(event) {{ this.listeners.get(event.type)?.(event); }}
}}
const input = new FakeTarget();
const todayButton = new FakeTarget();
const events = [];
const today = "2026-06-15";
const localToday = () => today;
function updateDateNavigation() {{ events.push(`navigation:${{input.value}}`); }}
function loadDay() {{ events.push(`load:${{input.value}}`); }}
{registration}
input.value = "2026-06-14";
todayButton.dispatchEvent(new Event("click"));
if (input.value !== today) throw new Error(`selected date: ${{input.value}}`);
if (JSON.stringify(events) !== JSON.stringify(["navigation:2026-06-15", "load:2026-06-15"])) {{
  throw new Error(JSON.stringify(events));
}}
"""
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for SPA behavior tests")
def test_spa_date_navigation_clamps_calendar_boundaries(comparison_db):
    page = TestClient(create_app(comparison_db)).get("/")
    assert page.status_code == 200
    start = page.text.index("    function createDateNavigator")
    end = page.text.index("    const dateNavigation", start)
    navigator = page.text[start:end]
    script = f"""
{navigator}
let today = "2025-12-31";
const navigation = createDateNavigator(() => today);
const requests = [];
function requestFor(selected, unit, offset) {{
  const date = navigation.shift(selected, unit, offset);
  requests.push(date);
  return date;
}}
if (requestFor("2024-01-31", "month", 1) !== "2024-02-29") throw new Error("month end");
if (requestFor("2024-02-29", "year", 1) !== "2025-02-28") throw new Error("leap day");
if (requestFor("2024-03-31", "month", -1) !== "2024-02-29") throw new Error("reverse month end");
if (requestFor("0012-01-01", "day", -1) !== "0012-01-01") throw new Error("minimum date");
today = "2024-02-29";
if (requestFor("2024-02-28", "day", 1) !== "2024-02-29") throw new Error("future clamp");
today = "2024-03-01";
if (requestFor("2024-02-29", "day", 1) !== "2024-03-01") throw new Error("today refresh");
if (JSON.stringify(requests) !== JSON.stringify([
  "2024-02-29", "2025-02-28", "2024-02-29", "0012-01-01", "2024-02-29", "2024-03-01"
])) throw new Error(JSON.stringify(requests));
"""
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for SPA behavior tests")
def test_spa_renders_session_explanation_and_paginated_play_lists(comparison_db):
    page = TestClient(create_app(comparison_db)).get("/")
    assert page.status_code == 200
    start = page.text.index("    const SCROBBLES_PER_PAGE = 20;")
    end = page.text.index("    async function loadDayDetails", start)
    renderer = page.text[start:end]
    script = """
class FakeNode {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.className = "";
    this.textContent = "";
    this.style = {setProperty() {}};
    this.attributes = {};
    this.listeners = {};
    this.disabled = false;
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = [...nodes]; }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(type, callback) {
    (this.listeners[type] ||= []).push(callback);
  }
  click() {
    if (this.disabled) return;
    for (const callback of this.listeners.click || []) callback();
  }
  querySelectorAll(selector) {
    const className = selector.startsWith(".") ? selector.slice(1) : null;
    const found = [];
    const visit = (node) => {
      if (className && node.className.split(" ").includes(className)) found.push(node);
      for (const child of node.children) visit(child);
    };
    visit(this);
    return found;
  }
}
const detailBody = new FakeNode("main");
const document = {createElement: (tag) => new FakeNode(tag)};
const element = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const idTrackLabel = (count) => `${count} ID-style ${count === 1 ? "track" : "tracks"}`;
""" + renderer + """
function makeSession(number, playCount) {
  return {
    number,
    start: "2025-06-15T08:00:00Z",
    end: "2025-06-15T08:10:00Z",
    play_count: playCount,
    unique_artists: 1,
    unique_albums: 1,
    median_gap_minutes: null,
    high_confidence_mix: false,
    possible_mix: false,
    mix_clusters: [],
    album_clusters: [],
    mix_signals: [],
    plays: Array.from({length: playCount}, (_, index) => ({
      timestamp: new Date(Date.parse("2025-06-15T08:00:00Z") + index * 60000).toISOString(),
      track: `Track ${index + 1}`,
      artist: "Artist",
      album: "Album",
    })),
  };
}
renderSessions({
  gap_minutes: 30,
  sessions: [makeSession(1, 45), makeSession(2, 25), makeSession(3, 20)],
});
const explanations = detailBody.querySelectorAll(".session-explanation");
const lists = detailBody.querySelectorAll(".play-list");
if (explanations.length !== 1) throw new Error(`explanations: ${explanations.length}`);
if (lists.length !== 3) throw new Error(`lists: ${lists.length}`);
const sections = detailBody.querySelectorAll(".session");
const section = sections[0];
if (section.children.indexOf(explanations[0]) >= section.children.indexOf(lists[0])) {
  throw new Error("explanation is not before the play list");
}
if (lists.some((list) => list.children.length !== 20)) {
  throw new Error("each scrobble list must show at most 20 plays");
}
const paginations = detailBody.querySelectorAll(".play-pagination");
if (paginations.length !== 2) throw new Error(`paginations: ${paginations.length}`);
for (let index = 0; index < paginations.length; index++) {
  if (sections[index].children.indexOf(paginations[index]) > sections[index].children.indexOf(lists[index])) {
    throw new Error("pagination controls should be above their scrobble list");
  }
}
const pagination = paginations[0];
const [previous, status, next] = pagination.children;
if (previous.disabled !== true || next.disabled !== false) throw new Error("first-page button states");
if (status.textContent !== "Showing 1–20 of 45 · Page 1 of 3") throw new Error(status.textContent);
next.click();
if (lists[0].children.length !== 20 || status.textContent !== "Showing 21–40 of 45 · Page 2 of 3") {
  throw new Error("second page did not show plays 21–40");
}
next.click();
if (lists[0].children.length !== 5 || status.textContent !== "Showing 41–45 of 45 · Page 3 of 3") {
  throw new Error("last page did not show the remaining five plays");
}
if (next.disabled !== true || previous.disabled !== false) throw new Error("last-page button states");
next.click();
if (lists[0].children.length !== 5) throw new Error("disabled next button advanced past the last page");
previous.click();
if (lists[0].children.length !== 20 || status.textContent !== "Showing 21–40 of 45 · Page 2 of 3") {
  throw new Error("previous button did not return to page two");
}
const secondStatus = paginations[1].children[1];
if (secondStatus.textContent !== "Showing 1–20 of 25 · Page 1 of 2") {
  throw new Error("sessions should have independent pagination state");
}
paginations[1].children[2].click();
if (lists[1].children.length !== 5 || secondStatus.textContent !== "Showing 21–25 of 25 · Page 2 of 2") {
  throw new Error("second session did not paginate independently");
}
if (lists[0].children.length !== 20 || status.textContent !== "Showing 21–40 of 45 · Page 2 of 3") {
  throw new Error("changing one session altered another session's page");
}
if (sections[2].children.some((child) => child.className === "play-pagination")) {
  throw new Error("single-page list should not show pagination controls");
}
detailBody.replaceChildren();
renderSessions({gap_minutes: 30, sessions: []});
if (detailBody.querySelectorAll(".session-explanation").length !== 0) throw new Error("empty response rendered explanation");
"""
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_spa_is_served_from_fastapi(comparison_db):
    response = TestClient(create_app(comparison_db)).get("/")

    assert response.status_code == 200
    assert "<title>This Day in Scrobbles</title>" in response.text
    assert "<h1>This Day in Scrobbles</h1>" in response.text
    assert response.text.index("<h1>This Day in Scrobbles</h1>") < response.text.index(
        "A little time travel for your ears"
    )
    assert ".title-copy { text-align: center; }" in response.text
    assert ".date-nav { margin-top: 12px;" in response.text
    assert (
        "Compare today’s scrobbles with this date in your listening history."
        not in response.text
    )
    assert 'id="summary-chart"' in response.text
    assert 'id="year-label"' in response.text
    assert 'id="year-stats"' in response.text
    assert "/this-day/api/this-day?" in response.text
    assert "/this-day/api/day?" in response.text
    assert 'id="session-gap"' in response.text
    assert 'id="proxy-identity"' in response.text
    assert 'id="datasette-link"' in response.text
    assert 'href="__DATASETTE_URL__" hidden' in response.text
    assert 'id="proxy-identity-user-id"' not in response.text
    assert "User ID:" not in response.text
    assert ".identity-panel { display: flex;" in response.text
    assert "text-overflow: ellipsis; white-space: nowrap;" in response.text
    assert 'fetch("/this-day/api/whoami"' in response.text
    assert "loadProxyIdentity();" in response.text
    assert "<p>Sessions split after" not in response.text
    assert "Sessions split after the ${gapDescription}" in response.text
    assert response.text.index('"session-explanation",') < response.text.index(
        'const list = element("ol", "play-list")'
    )
    assert 'Possible mix / set' in response.text
    assert "DJ mix / set clusters" in response.text
    assert "Likely DJ mix / set · high confidence" in response.text
    assert "data-date-unit=\"day\"" in response.text
    assert "data-date-unit=\"month\"" in response.text
    assert "data-date-unit=\"year\"" in response.text
    assert 'id="today-button"' in response.text
    assert ".date-nav #today-button" in response.text
    assert "bindTodayButton(input, todayButton, localToday" in response.text
    assert "inputElement.value = todayProvider();" in response.text
    assert "input.max = today;" in response.text
    assert "function createDateNavigator" in response.text
    assert "const dateNavigation = createDateNavigator" in response.text
    assert "Album runs" in response.text
    assert "Possible complete album play" in response.text
    assert "not a verified release tracklist" in response.text
    assert "const loadSelectedDay = createDayLoader(requestDayData);" in response.text
    assert "const SCROBBLES_PER_PAGE = 20;" in response.text
    assert '"play-pagination"' in response.text


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for SPA behavior tests")
def test_comparison_chart_shows_each_scrobble_year(comparison_db):
    page = TestClient(create_app(comparison_db)).get("/")
    assert page.status_code == 200
    start = page.text.index("    function comparisonLabel")
    end = page.text.index("    function renderCard", start)
    renderer = page.text[start:end]
    script = """
class FakeNode {
  constructor() {
    this.children = [];
    this.style = {setProperty() {}};
    this.attributes = {};
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = [...nodes]; }
  setAttribute(name, value) { this.attributes[name] = value; }
}
const chart = new FakeNode();
const caption = new FakeNode();
const document = {querySelector: () => caption};
const element = (tag, className, text) => {
  const node = new FakeNode();
  node.className = className;
  node.textContent = text;
  return node;
};
const localToday = () => "2026-12-29";
__RENDERER__
renderCountChart([
  {years_ago: 0, date: "2026-12-29", scrobbles: 8},
  {years_ago: 1, date: "2025-12-29", scrobbles: 6},
  {years_ago: 5, date: "2021-12-29", scrobbles: 4},
  {years_ago: 10, date: "2016-12-29", scrobbles: 2},
], "2026-12-29");
const years = chart.children.map((column) => column.children.at(-1).textContent);
if (JSON.stringify(years) !== JSON.stringify(["2026", "2025", "2021", "2016"])) {
  throw new Error(JSON.stringify(years));
}
"""
    script = script.replace("__RENDERER__", renderer)
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for SPA behavior tests")
def test_spa_displays_proxy_identity_and_handles_missing_identity(comparison_db):
    page = TestClient(create_app(comparison_db)).get("/")
    assert page.status_code == 200
    start = page.text.index("    async function loadProxyIdentity()")
    end = page.text.index("    function bindTodayButton", start)
    loader = page.text[start:end]
    script = f"""
class FakeNode {{
  constructor() {{ this.attributes = new Map(); this.textContent = ""; }}
  setAttribute(name, value) {{ this.attributes.set(name, value); }}
}}
const panel = new FakeNode();
const email = new FakeNode();
const elements = new Map([
  ["#proxy-identity", panel],
  ["#proxy-identity-email", email],
]);
const document = {{querySelector: (selector) => elements.get(selector)}};
let response = {{
  status: 200,
  ok: true,
  json: async () => ({{user_id: "owner-123", email: "owner@example.test"}}),
}};
const requests = [];
globalThis.fetch = async (...args) => {{ requests.push(args); return response; }};
{loader}
await loadProxyIdentity();
if (panel.attributes.get("data-state") !== "ready") throw new Error("identity not marked ready");
if (email.textContent !== "owner@example.test") throw new Error(email.textContent);
if (requests[0][0] !== "/this-day/api/whoami" || requests[0][1].cache !== "no-store") {{
  throw new Error(JSON.stringify(requests[0]));
}}
response = {{status: 401, ok: false, json: async () => ({{}})}};
await loadProxyIdentity();
if (panel.attributes.get("data-state") !== "unavailable") throw new Error("401 state");
if (email.textContent !== "") throw new Error("stale email remained visible");
"""
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_spa_is_mounted_on_datasette_and_root_redirects_to_it(comparison_db):
    from scrobbledb.serve import build_datasette

    datasette = build_datasette(comparison_db)
    try:
        with TestClient(datasette.app()) as client:
            homepage = client.get("/", follow_redirects=False)
            page = client.get("/this-day/")
            summary = client.get(
                "/this-day/api/this-day",
                params={"date": "2026-06-15", "timezone": "America/Los_Angeles"},
            )
            details = client.get(
                "/this-day/api/day",
                params={"date": "2025-06-15", "timezone": "America/Los_Angeles"},
            )
            maximum_date = client.get(
                "/this-day/api/this-day",
                params={"date": "9999-12-31", "timezone": "UTC"},
            )
            maximum_date_detail = client.get(
                "/this-day/api/day",
                params={"date": "9999-12-31", "timezone": "UTC"},
            )
            near_maximum_dates = [
                ("9999-12-30", "UTC"),
                ("9999-12-30", "Etc/GMT+12"),
                ("9999-12-29", "Etc/GMT+12"),
                ("9999-12-30", "Pacific/Kiritimati"),
            ]
            near_maximum_responses = [
                (
                    client.get(
                        "/this-day/api/this-day",
                        params={"date": day, "timezone": timezone_name},
                    ),
                    client.get(
                        "/this-day/api/day",
                        params={"date": day, "timezone": timezone_name},
                    ),
                )
                for day, timezone_name in near_maximum_dates
            ]

        assert homepage.status_code == 307
        assert homepage.headers["location"] == "/this-day/"
        assert page.status_code == 200
        assert 'id="summary-chart"' in page.text
        assert f'href="/{comparison_db.stem}/"' in page.text
        assert 'id="datasette-link"' in page.text
        assert 'href="__DATASETTE_URL__" hidden' not in page.text
        assert summary.status_code == 200
        assert [
            item["years_ago"] for item in summary.json()["comparisons"]
        ] == [0, 1, 5, 10]
        assert details.status_code == 200
        assert details.json()["play_count"] == 4
        assert maximum_date.status_code == 422
        assert maximum_date_detail.status_code == 422
        assert maximum_date.json()["detail"] == (
            "Date must be earlier than 9999-12-31."
        )
        assert maximum_date_detail.json()["detail"] == maximum_date.json()["detail"]
        assert all(
            response.status_code == 200
            for responses in near_maximum_responses
            for response in responses
        )
    finally:
        datasette.close()


def test_this_day_mount_enforces_datasette_permissions_before_database_reads(
    comparison_db, monkeypatch
):
    from datasette import hookimpl
    from datasette.plugins import pm
    from datasette.tokens import TokenInvalid

    from scrobbledb import this_day as this_day_module
    from scrobbledb.datasette_plugin import config as plugin_config
    from scrobbledb.serve import build_datasette

    class AuthPlugin:
        @hookimpl
        def actor_from_request(self, datasette, request):
            if request.headers.get("authorization") == "Bearer invalid":
                raise TokenInvalid()
            if request.headers.get("x-this-day-actor") == "reader":
                return {"id": "reader"}

    load_config = plugin_config.load_config

    def restricted_config(database_name):
        config = load_config(database_name)
        config["settings"]["sql_time_limit_ms"] = 4321
        config["permissions"] = {
            "view-instance": {"id": "reader"},
            "view-database": {"id": "reader"},
            "view-table": {"id": "reader"},
        }
        return config

    monkeypatch.setattr(plugin_config, "load_config", restricted_config)
    fetchall = this_day_module._fetchall
    query_time_limits = []

    def record_fetchall(conn, sql, params=(), *, time_limit_ms=None):
        query_time_limits.append(time_limit_ms)
        return fetchall(conn, sql, params, time_limit_ms=time_limit_ms)

    monkeypatch.setattr(this_day_module, "_fetchall", record_fetchall)
    datasette = build_datasette(comparison_db)
    target_database = datasette.get_database()
    database_reads = []
    this_day_reads = []
    execute_fn = target_database.execute_fn

    async def record_database_read(fn):
        database_reads.append(fn)
        if fn.__name__ == "read_from_prepared_connection":
            this_day_reads.append(fn)
        return await execute_fn(fn)

    monkeypatch.setattr(target_database, "execute_fn", record_database_read)
    auth_plugin = AuthPlugin()
    pm.register(auth_plugin, name="test_this_day_permissions")

    try:
        with TestClient(datasette.app()) as client:
            # Datasette may inspect tables during application startup; count
            # only reads that happen in response to the protected requests.
            database_reads.clear()
            requests = [
                (
                    "/this-day/api/this-day",
                    {"date": "2026-06-15", "timezone": "UTC"},
                ),
                (
                    "/this-day/api/day",
                    {"date": "2025-06-15", "timezone": "UTC"},
                ),
            ]
            for path, params in requests:
                response = client.get(path, params=params)
                assert response.status_code == 403
                assert response.headers["cache-control"] == "private, no-store"
                assert database_reads == []

            invalid_token = client.get(
                requests[0][0],
                params=requests[0][1],
                headers={"Authorization": "Bearer invalid"},
            )
            assert invalid_token.status_code == 401
            assert invalid_token.headers["cache-control"] == "private, no-store"
            assert database_reads == []

            headers = {"x-this-day-actor": "reader"}
            page = client.get("/this-day/", headers=headers)
            assert page.status_code == 200
            database_reads.clear()
            this_day_reads.clear()

            identity = client.get(
                "/this-day/api/whoami",
                headers={
                    **headers,
                    "X-ExeDev-UserID": "user-123",
                    "X-ExeDev-Email": "reader@example.test",
                },
            )
            assert identity.status_code == 200
            assert identity.json() == {
                "user_id": "user-123",
                "email": "reader@example.test",
            }
            assert identity.headers["cache-control"] == "private, no-store"
            assert this_day_reads == []

            summary = client.get(requests[0][0], params=requests[0][1], headers=headers)
            assert summary.status_code == 200
            assert len(this_day_reads) == 1
            assert query_time_limits
            assert set(query_time_limits) == {4321}
            assert summary.headers["cache-control"] == "private, no-store"
            assert {
                name.strip().lower()
                for name in summary.headers["vary"].split(",")
            } >= {"authorization", "cookie", "origin"}

            query_time_limits.clear()
            details = client.get(requests[1][0], params=requests[1][1], headers=headers)
            assert details.status_code == 200
            assert len(this_day_reads) == 2
            assert query_time_limits
            assert set(query_time_limits) == {4321}
    finally:
        pm.unregister(auth_plugin)
        datasette.close()


def test_uninitialized_database_returns_helpful_error(tmp_path):
    empty_database = tmp_path / "empty.sqlite"
    sqlite3.connect(empty_database).close()

    response = TestClient(create_app(empty_database)).get(
        "/api/this-day", params={"date": "2026-06-15", "timezone": "UTC"}
    )

    assert response.status_code == 503
    assert "Database is not initialized" in response.json()["detail"]
