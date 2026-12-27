"""Tests for the read-only This Day in My Scrobbles web app."""

import sqlite3
from datetime import date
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


def test_api_reports_malformed_nearby_timestamp_as_service_error(comparison_db):
    with sqlite3.connect(comparison_db) as conn:
        conn.execute(
            "INSERT INTO plays (timestamp, track_id) VALUES (?, ?)",
            ("2025-06-15Tnot-a-timestamp", "t1"),
        )

    response = TestClient(create_app(comparison_db)).get(
        "/api/this-day",
        params={"date": "2026-06-15", "timezone": "America/Los_Angeles"},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Database contains a malformed scrobble timestamp."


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


def test_spa_is_served_from_fastapi(comparison_db):
    response = TestClient(create_app(comparison_db)).get("/")

    assert response.status_code == 200
    assert "This Day in" in response.text
    assert 'id="summary-chart"' in response.text
    assert "/this-day/api/this-day?" in response.text


def test_spa_is_mounted_on_datasette_without_changing_its_root(comparison_db):
    from scrobbledb.serve import build_datasette

    datasette = build_datasette(comparison_db)
    try:
        with TestClient(datasette.app()) as client:
            homepage = client.get("/")
            page = client.get("/this-day/")
            summary = client.get(
                "/this-day/api/this-day",
                params={"date": "2026-06-15", "timezone": "America/Los_Angeles"},
            )

        assert homepage.status_code == 200
        assert 'href="/this-day/"' in homepage.text
        assert page.status_code == 200
        assert 'id="summary-chart"' in page.text
        assert summary.status_code == 200
        assert [
            item["years_ago"] for item in summary.json()["comparisons"]
        ] == [0, 1, 5, 10]
    finally:
        datasette.close()


def test_uninitialized_database_returns_helpful_error(tmp_path):
    empty_database = tmp_path / "empty.sqlite"
    sqlite3.connect(empty_database).close()

    response = TestClient(create_app(empty_database)).get(
        "/api/this-day", params={"date": "2026-06-15", "timezone": "UTC"}
    )

    assert response.status_code == 503
    assert "Database is not initialized" in response.json()["detail"]
