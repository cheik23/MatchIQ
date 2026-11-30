from datetime import date

from backend.app.openfootball_provider import normalize_fixture


def test_normalize_fixture_maps_english_local_kickoff_to_utc():
    row, reason = normalize_fixture(
        "en.1.json",
        "Premier League 2026/27",
        {"date": "2026-10-31", "time": "12:30", "team1": "Arsenal FC", "team2": "Chelsea FC"},
        date(2026, 10, 26),
        date(2026, 11, 24),
    )
    assert reason is None
    assert row is not None
    assert row["data_source"] == "openfootball"
    assert row["competition"] == "Angleterre · Premier League"
    # UK daylight-saving time has already ended by 31 October 2026.
    assert row["kickoff"].startswith("2026-10-31T12:30:00+00:00")


def test_normalize_fixture_does_not_invent_missing_kickoff_time():
    row, reason = normalize_fixture(
        "fr.1.json",
        "French Ligue 1 2026/27",
        {"date": "2026-10-31", "team1": "Paris FC", "team2": "Lyon"},
        date(2026, 10, 26),
        date(2026, 11, 24),
    )
    assert row is None
    assert reason == "missing_time"


def test_normalize_fixture_skips_matches_outside_window():
    row, reason = normalize_fixture(
        "es.1.json",
        "La Liga 2026/27",
        {"date": "2026-12-10", "time": "20:00", "team1": "A", "team2": "B"},
        date(2026, 10, 26),
        date(2026, 11, 24),
    )
    assert row is None
    assert reason == "outside_window"
