import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.main import create_app


def test_analyst_report_includes_historical_context_when_available(tmp_path):
    db = tmp_path / "analyst_history.sqlite3"
    client = TestClient(create_app(db))

    kickoff = datetime.now(timezone.utc) + timedelta(days=45)
    now = datetime.now(timezone.utc)

    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
               (id, competition, home_team, away_team, kickoff,
                home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "future-history-1",
                "Europe · Bundesliga",
                "Team Alpha",
                "Team Beta",
                kickoff.isoformat(),
                None,
                None,
                "espn",
                now.isoformat(),
            ),
        )

        for i in range(24):
            date = now - timedelta(days=365) + timedelta(days=i * 10)

            if i % 2 == 0:
                home, away = "Team Alpha", f"Opponent {i}"
                home_score, away_score = (2 if i % 3 else 1), 0
            else:
                home, away = f"Opponent {i}", "Team Beta"
                home_score, away_score = 1, (2 if i % 4 else 1)

            conn.execute(
                """INSERT INTO historical_matches
                   (id, competition, home_team, away_team, kickoff,
                    home_score, away_score, data_source, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    f"history-{i}",
                    "1. Fußball-Bundesliga 2024/2025",
                    home,
                    away,
                    date.isoformat(),
                    home_score,
                    away_score,
                    "openligadb",
                    now.isoformat(),
                ),
            )

    response = client.post(
        "/api/analysis/report",
        json={
            "match_id": "future-history-1",
            "depth": "maximum",
            "behavior": "explain",
        },
    )
    assert response.status_code == 200, response.text
    report = response.json()
    auto = report["pre_match_analysis"]

    assert auto["model"]["historical_results_used"] >= 20
    assert report["historical_results_available"] is True
    assert report["advanced_team_statistics_available"] is False
    assert report["real_odds_available"] is False
    assert "DONNÉES HISTORIQUES UTILISÉES" in report["report_text"]
    assert "Résultats compatibles utilisés :" in report["report_text"]
    assert (
        "Indisponible : l'application ne dispose pas encore d'un "
        "historique statistique consolidé"
    ) not in report["report_text"]


def test_analyst_health_reports_local_historical_results(tmp_path):
    db = tmp_path / "analyst_health_history.sqlite3"
    client = TestClient(create_app(db))

    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO historical_matches
               (id, competition, home_team, away_team, kickoff,
                home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "history-health-1",
                "Bundesliga",
                "Team A",
                "Team B",
                "2025-01-01T15:00:00+00:00",
                2,
                1,
                "openligadb",
                "2025-01-01T18:00:00+00:00",
            ),
        )

    response = client.get("/api/analyst/health")
    assert response.status_code == 200, response.text
    status = response.json()
    assert status["historical_results_available"] is True
    assert status["historical_results_count"] == 1
    assert status["advanced_team_statistics_connected"] is False
