import sqlite3
from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient
from backend.app import main as main_module
from backend.app import football_data_org_provider as provider


def test_football_data_org_status_does_not_make_network_call(tmp_path, monkeypatch):
    monkeypatch.delenv("FOOTBALL_DATA_API_KEY", raising=False)
    monkeypatch.delenv("FOOTBALL_DATA_TOKEN", raising=False)
    monkeypatch.delenv("FOOTBALL_DATA_ORG_API_KEY", raising=False)
    monkeypatch.setattr(provider, "_api_key", lambda: (_ for _ in ()).throw(provider.FootballDataOrgConfigurationError("missing")))
    client = TestClient(main_module.create_app(tmp_path / "status.sqlite3"))
    response = client.get("/api/sources/football-data-org/status")
    assert response.status_code == 200
    assert response.json()["configured"] is False


def test_football_data_org_refresh_uses_mocked_provider_and_preserves_calendar(tmp_path, monkeypatch):
    # Use relative dates: production correctly rejects unscored fixtures
    # whose kickoff is already in the past.
    now = datetime.now(timezone.utc)
    today = now.date()
    future_kickoff = (now + timedelta(days=1)).replace(microsecond=0).isoformat()
    historical_kickoff = (now - timedelta(days=7)).replace(microsecond=0).isoformat()

    payload = {
        "status": "ok",
        "source": "football-data.org API v4",
        "window_start": (today - timedelta(days=14)).isoformat(),
        "window_end": (today + timedelta(days=3)).isoformat(),
        "raw_matches_received": 2,
        "invalid_matches_skipped": 0,
        "competitions": ["England · Premier League"],
        "matches": [
            {
                "id": "football-data-org:555",
                "competition": "England · Premier League",
                "home_team": "Arsenal",
                "away_team": "Chelsea",
                "kickoff": future_kickoff,
                "home_score": None,
                "away_score": None,
                "data_source": "football-data.org",
                "updated_at": now.isoformat(),
            },
            {
                "id": "football-data-org:554",
                "competition": "England · Premier League",
                "home_team": "Liverpool",
                "away_team": "Everton",
                "kickoff": historical_kickoff,
                "home_score": 2,
                "away_score": 0,
                "data_source": "football-data.org",
                "updated_at": now.isoformat(),
            },
        ],
        "note": "test",
    }

    monkeypatch.setattr(provider, "fetch_matches", lambda start, end: payload)
    client = TestClient(main_module.create_app(tmp_path / "refresh.sqlite3"))
    response = client.post("/api/sources/football-data-org/refresh?days_ahead=3")

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["matches_added"] == 1
    assert data["historical_results_added"] == 1

    with sqlite3.connect(tmp_path / "refresh.sqlite3") as conn:
        assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0] == 1


def test_recommendations_endpoint_returns_prediction_without_claiming_value(tmp_path, monkeypatch):
    from backend.app import prediction_engine
    db = tmp_path / "recommendations.sqlite3"
    client = TestClient(main_module.create_app(db))
    now = datetime.now(timezone.utc)
    kickoff = (now + timedelta(days=2)).isoformat()
    old_kickoff = (now - timedelta(days=8)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("""INSERT INTO matches
            (id,competition,home_team,away_team,kickoff,home_score,away_score,data_source,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            ("api-football:777", "Angleterre · Premier League", "Arsenal", "Chelsea", kickoff, None, None, "api_football", now.isoformat()))
        conn.execute("""INSERT INTO historical_matches
            (id,competition,home_team,away_team,kickoff,home_score,away_score,data_source,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            ("history:1", "Angleterre · Premier League", "Arsenal", "Liverpool", old_kickoff, 2, 0, "openfootball", now.isoformat()))
    monkeypatch.setattr(prediction_engine, "build_pre_match_prediction", lambda match, history: {
        "market_probabilities": {"home_win": 0.56, "draw": 0.24, "away_win": 0.20},
        "historical_results_used": 45, "home_team_form": {"form":"WWD"},
        "away_team_form": {"form":"LDW"}, "model": {"name":"test"},
    })
    response = client.get("/api/recommendations/bets?days_ahead=7&limit=10")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["recommendations"] == []
    assert len(data["prediction_only_without_fresh_odds"]) == 1
    candidate = data["prediction_only_without_fresh_odds"][0]
    assert candidate["real_odds_available"] is False
    assert candidate["status"] == "prediction_without_odds"
    assert candidate["expected_return_percent"] is None
