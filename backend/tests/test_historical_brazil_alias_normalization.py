import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.prediction_engine import _competition_family, _text_key


def test_brazilian_competition_and_bahia_aliases_normalize_consistently():
    assert _text_key("EC Bahia") == _text_key("Bahia")
    assert _text_key("Esporte Clube Bahia") == _text_key("Bahia")
    assert _text_key("São Paulo FC") == _text_key("São Paulo")
    assert _competition_family("Amérique du Sud · Brasileirão") == "brazil serie a"
    assert _competition_family("Brazil · Campeonato Brasileiro Série A") == "brazil serie a"


def test_analyst_recognizes_brazilian_history_under_alternate_provider_labels(tmp_path):
    db = tmp_path / "brazil_alias_context.sqlite3"
    client = TestClient(create_app(db))
    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(days=20)

    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
               (id, competition, home_team, away_team, kickoff,
                home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?)""",
            (
                "brazil-alias-upcoming",
                "Amérique du Sud · Brasileirão",
                "Bahia",
                "São Paulo",
                kickoff.isoformat(),
                "espn",
                now.isoformat(),
            ),
        )

        for index in range(24):
            date = now - timedelta(days=2 + index * 5)
            home = f"Opponent Home {index}"
            away = f"Opponent Away {index}"
            if index == 0:
                home = "EC Bahia"
                away = "Opponent Away 0"
            elif index == 1:
                home = "Opponent Home 1"
                away = "São Paulo FC"
            conn.execute(
                """INSERT INTO historical_matches
                   (id, competition, home_team, away_team, kickoff,
                    home_score, away_score, data_source, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    f"brazil-history-{index}",
                    "Brazil · Campeonato Brasileiro Série A",
                    home,
                    away,
                    date.isoformat(),
                    2 if index % 3 else 1,
                    1 if index % 4 else 0,
                    "football-data.org",
                    now.isoformat(),
                ),
            )

    response = client.post(
        "/api/analysis/report",
        json={
            "match_id": "brazil-alias-upcoming",
            "depth": "maximum",
            "behavior": "explain",
        },
    )
    assert response.status_code == 200, response.text
    report = response.json()
    context = report["recent_team_context"]
    assert context["teams"]["home"]["matches_used"] >= 1
    assert context["teams"]["away"]["matches_used"] >= 1
    assert context.get("complete") is True
    assert "model" in report["pre_match_analysis"]
    assert report["pre_match_analysis"]["model"]["historical_results_used"] >= 20
