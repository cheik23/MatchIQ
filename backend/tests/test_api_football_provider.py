from datetime import date, datetime, timezone

from fastapi.testclient import TestClient

from backend.app import api_football_provider as provider
from backend.app.main import create_app


def sample_fixture():
    return {
        "fixture": {"id": 991234, "timestamp": int(datetime(2026, 10, 31, 15, 0, tzinfo=timezone.utc).timestamp())},
        "league": {"id": 39, "name": "Premier League", "country": "England", "season": 2026},
        "teams": {"home": {"id": 1, "name": "Arsenal"}, "away": {"id": 2, "name": "Chelsea"}},
        "goals": {"home": None, "away": None},
    }


def test_normalize_fixture_uses_stable_provider_prefix_and_timezone():
    row, reason = provider.normalize_fixture(sample_fixture(), date(2026, 10, 27), date(2026, 11, 25))
    assert reason is None
    assert row is not None
    assert row["id"] == "api-football:991234"
    assert row["data_source"] == "api_football"
    assert row["competition"] == "Angleterre · Premier League"
    assert row["kickoff"].startswith("2026-10-31T15:00:00+00:00")


def test_normalize_fixture_rejects_missing_ids_and_teams():
    item = sample_fixture()
    item["fixture"]["id"] = None
    row, reason = provider.normalize_fixture(item, date(2026, 10, 27), date(2026, 11, 25))
    assert row is None
    assert reason == "invalid_fixture"


def test_normalize_fixture_rejects_outside_window():
    row, reason = provider.normalize_fixture(sample_fixture(), date(2026, 11, 1), date(2026, 11, 25))
    assert row is None
    assert reason == "outside_window"


def test_refresh_route_uses_provider_and_persists_to_test_db(tmp_path, monkeypatch):
    payload = {
        "status": "ok", "source": "API-FOOTBALL v3", "window_start": "2026-10-27", "window_end": "2026-11-25",
        "days_requested": 30, "days_processed": 30, "network_requests_made": 30, "cache_hits": 0,
        "daily_quota_remaining": 70, "per_minute_quota_remaining": 9,
        "raw_fixtures_scanned": 1, "fixtures_found": 1, "competitions_with_fixtures": 1,
        "invalid_fixtures_skipped": 0, "items": [provider.normalize_fixture(sample_fixture(), date(2026, 10, 27), date(2026, 11, 25))[0]],
        "failures": [], "note": "test",
    }
    monkeypatch.setattr(provider, "fetch_api_football_fixtures", lambda days_ahead=30: payload)
    client = TestClient(create_app(tmp_path / "api-football-test.sqlite3"))
    response = client.post("/api/sources/api-football/refresh")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["api_football_added"] == 1
    data = client.get("/api/matches").json()
    assert data["count"] == 1
    assert data["items"][0]["data_source"] == "api_football"


def test_missing_key_is_reported_without_network(monkeypatch, tmp_path):
    monkeypatch.delenv("API_FOOTBALL_KEY", raising=False)
    monkeypatch.delenv("APISPORTS_API_KEY", raising=False)
    monkeypatch.setattr(provider.Path, "home", lambda: tmp_path)
    try:
        provider._api_key()
    except provider.ApiFootballConfigurationError:
        return
    raise AssertionError("Expected missing-key configuration error")
