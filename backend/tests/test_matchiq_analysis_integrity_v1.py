import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app import main
from backend.app import prediction_engine


def test_analysis_matches_route_deduplicates_provider_fixtures(
    tmp_path, monkeypatch
):
    db = tmp_path / "analysis_dedupe.sqlite3"
    app = main.create_app(db)
    now = datetime.now(timezone.utc)
    kickoff = (now + timedelta(days=2)).isoformat()

    with sqlite3.connect(db) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS matchiq_odds_cache (
                fixture_id TEXT PRIMARY KEY,
                match_id TEXT NOT NULL,
                odds_json TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                raw_events INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ok'
            )
        """)

        fixtures = [
            (
                "openligadb:fixture-100",
                "Europe · UEFA Champions League",
                "Arsenal FC",
                "Chelsea FC",
                kickoff,
                "openligadb",
                now.isoformat(),
            ),
            (
                "espn:fixture-200",
                "Europe · UEFA Champions League",
                "Arsenal",
                "Chelsea",
                kickoff,
                "espn",
                now.isoformat(),
            ),
        ]

        conn.executemany("""
            INSERT INTO matches (
                id, competition, home_team, away_team, kickoff,
                home_score, away_score, data_source, updated_at
            )
            VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?)
        """, fixtures)

    captured = []

    def fake_build_match_analysis(match, history, odds, now=None):
        captured.append(match)
        return {
            "match_id": match["id"],
            "data_source": match["data_source"],
        }

    monkeypatch.setattr(
        "backend.app.match_analysis_service.build_match_analysis",
        fake_build_match_analysis,
    )

    response = TestClient(app).get(
        "/api/analysis/matches?days_ahead=7&limit=10"
    )

    assert response.status_code == 200, response.text
    payload = response.json()

    assert payload["raw_matches_eligible"] == 2
    assert payload["matches_eligible"] == 1
    assert payload["duplicate_fixtures_removed"] == 1
    assert payload["reports_returned"] == 1
    assert len(captured) == 1

    # ESPN possède une priorité supérieure à OpenLigaDB dans le service.
    assert payload["reports"][0]["data_source"] == "espn"


def test_recent_team_context_fails_closed_when_deduplication_fails(
    monkeypatch,
):
    def failed_deduplication(rows):
        raise RuntimeError("simulated deduplication failure")

    monkeypatch.setattr(
        prediction_engine,
        "_dedupe_historical_rows",
        failed_deduplication,
    )

    now = datetime.now(timezone.utc)
    match = {
        "competition": "England · Premier League",
        "kickoff": (now + timedelta(days=2)).isoformat(),
        "home_team": "Arsenal",
        "away_team": "Chelsea",
    }

    raw_history = [{
        "competition": "England · Premier League",
        "kickoff": (now - timedelta(days=2)).isoformat(),
        "home_team": "Arsenal",
        "away_team": "Opponent",
        "home_score": 3,
        "away_score": 0,
        "data_source": "test",
    }]

    context = main._matchiq_build_recent_team_context(
        match,
        raw_history,
    )

    assert context["available"] is False
    assert context["complete"] is False
    assert context["coverage"] == "error"
    assert context["deduplication_status"] == "failed"
    assert context["teams"]["home"]["matches_used"] == 0
    assert context["teams"]["away"]["matches_used"] == 0
    assert context["teams"]["home"]["recent_matches"] == []
    assert context["teams"]["away"]["recent_matches"] == []
    assert "déduplication" in context["reason"].lower()
