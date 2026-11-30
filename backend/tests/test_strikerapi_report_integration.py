import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.main import create_app


def _insert_match(db, match_id, competition, home, away, kickoff, home_score=None, away_score=None):
    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
               (id, competition, home_team, away_team, kickoff,
                home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (match_id, competition, home, away, kickoff, home_score, away_score,
             "espn", datetime.now(timezone.utc).isoformat()),
        )


def test_report_automatically_connects_bookmaker_odds_and_season_stats(tmp_path, monkeypatch):
    from backend.app import strikerapi_provider

    db = tmp_path / "striker_report.sqlite3"
    app = create_app(db)
    now = datetime.now(timezone.utc)
    kickoff = (now + timedelta(days=3)).replace(microsecond=0)
    _insert_match(db, "future-1", "France · Ligue 1", "Paris Saint-Germain", "Marseille", kickoff.isoformat())
    monkeypatch.setenv("STRIKERAPI_API_KEY", "test-key-not-real")
    calls = []

    def fake_call_tool(tool, params):
        calls.append((tool, dict(params)))
        if tool == "list_games":
            return {"games": [{
                "game_id": "striker-future-1", "starts_at": kickoff.isoformat(),
                "status": "scheduled",
                "home": {"team_id": "11", "name": "Paris Saint-Germain"},
                "away": {"team_id": "22", "name": "Marseille"},
            }]}, {"credits_used": 2, "credits_remaining": 497}
        if tool == "get_odds":
            return {"games": [{
                "game_id": "striker-future-1", "starts_at": kickoff.isoformat(),
                "home": {"name": "Paris Saint-Germain"},
                "away": {"name": "Marseille"},
                "books": [{
                    "provider": "Book A", "source": "daily",
                    "captured_at": datetime.now(timezone.utc).isoformat(),
                    "home_ml_open": -120, "draw_ml_open": 240, "away_ml_open": 300,
                }],
            }]}, {"credits_used": 5, "credits_remaining": 492}
        if tool == "get_team_stats":
            return {"season": params["season"], "teams": [
                {"team_id": "11", "games": 12, "xg_for": 1.9, "possession_pct": 61.0},
                {"team_id": "22", "games": 12, "xg_for": 1.2, "possession_pct": 48.0},
            ]}, {"credits_used": 5, "credits_remaining": 487}
        raise AssertionError(f"Unexpected StrikerAPI tool: {tool}")

    monkeypatch.setattr(strikerapi_provider, "call_tool", fake_call_tool)
    client = TestClient(app)
    response = client.post("/api/analysis/report", json={
        "match_id": "future-1", "depth": "maximum", "behavior": "explain",
    })
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["strikerapi_automation"]["status"] == "odds_fetched"
    assert report["strikerapi_bookmaker_odds"]["status"] == "fresh"
    assert report["strikerapi_bookmaker_odds"]["books"][0]["bookmaker"] == "Book A"
    assert report["real_odds_available"] is True
    assert report["strikerapi_team_stats"]["status"] == "available"
    assert report["strikerapi_team_stats"]["home"]["data"]["xg_for"] == 1.9
    assert [tool for tool, _ in calls] == ["list_games", "get_odds", "get_team_stats"]
    budget = client.get("/api/sources/strikerapi/budget").json()["budget"]
    assert budget["spent_by_matchiq_today"] == 12


def test_past_match_report_automatically_fetches_exact_completed_match_stats(tmp_path, monkeypatch):
    from backend.app import strikerapi_provider

    db = tmp_path / "striker_past_report.sqlite3"
    app = create_app(db)
    now = datetime.now(timezone.utc)
    kickoff = (now - timedelta(days=3)).replace(microsecond=0)
    _insert_match(db, "past-1", "France · Ligue 1", "Paris Saint-Germain", "Marseille", kickoff.isoformat(), 2, 1)
    monkeypatch.setenv("STRIKERAPI_API_KEY", "test-key-not-real")
    calls = []

    def fake_call_tool(tool, params):
        calls.append((tool, dict(params)))
        source = {
            "game_id": "striker-past-1", "starts_at": kickoff.isoformat(),
            "status": "final",
            "home": {"team_id": "11", "name": "Paris Saint-Germain", "score": 2},
            "away": {"team_id": "22", "name": "Marseille", "score": 1},
        }
        if tool == "list_games":
            return {"games": [source]}, {"credits_used": 2, "credits_remaining": 497}
        if tool == "get_game":
            return {
                "game": source,
                "team_stats": [
                    {"team_id": "11", "home": True, "xg": 2.1, "shots": 14, "possession_pct": 60},
                    {"team_id": "22", "home": False, "xg": 0.9, "shots": 8, "possession_pct": 40},
                ],
                "players": [{"player_id": "p1", "name": "Player One", "team_id": "11", "goals": 1, "assists": 1}],
                "key_events": [{"minute": 30, "type": "goal", "player": "Player One"}],
            }, {"credits_used": 5, "credits_remaining": 492}
        raise AssertionError(f"Unexpected StrikerAPI tool: {tool}")

    monkeypatch.setattr(strikerapi_provider, "call_tool", fake_call_tool)
    client = TestClient(app)
    response = client.get("/api/analysis/match/past-1")
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["strikerapi_automation"]["status"] == "match_stats_fetched"
    assert report["strikerapi_match_stats"]["status"] == "available"
    assert report["statistics_available"] is True
    assert report["player_statistics_available"] is True
    assert [tool for tool, _ in calls] == ["list_games", "get_game"]
    budget = client.get("/api/sources/strikerapi/budget").json()["budget"]
    assert budget["spent_by_matchiq_today"] == 7
