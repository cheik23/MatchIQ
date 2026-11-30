import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.main import create_app


def test_analyst_exposes_recent_team_results_even_when_competition_model_lacks_history(tmp_path):
    db = tmp_path / "cross_competition_context.sqlite3"
    client = TestClient(create_app(db))
    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(days=30)

    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
               (id, competition, home_team, away_team, kickoff,
                home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?)""",
            ("future-cup-1", "England · FA Cup", "Team Alpha", "Team Beta",
             kickoff.isoformat(), "espn", now.isoformat()),
        )
        fixtures = [
            ("a1", "England · Premier League", "Team Alpha", "Opponent 1", 2, 0, 1),
            ("a2", "England · Premier League", "Opponent 2", "Team Alpha", 1, 1, 5),
            ("a3", "England · Premier League", "Team Alpha", "Opponent 3", 0, 2, 9),
            ("b1", "England · Premier League", "Team Beta", "Opponent 4", 3, 1, 2),
            ("b2", "England · League Cup", "Opponent 5", "Team Beta", 0, 1, 6),
            ("b3", "England · Premier League", "Team Beta", "Opponent 6", 1, 1, 10),
        ]
        for match_id, competition, home, away, hs, aws, days_ago in fixtures:
            date = now - timedelta(days=days_ago)
            conn.execute(
                """INSERT INTO historical_matches
                   (id, competition, home_team, away_team, kickoff,
                    home_score, away_score, data_source, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (match_id, competition, home, away, date.isoformat(), hs, aws,
                 "openfootball", now.isoformat()),
            )

    response = client.post("/api/analysis/report", json={
        "match_id": "future-cup-1", "depth": "maximum", "behavior": "explain"
    })
    assert response.status_code == 200, response.text
    report = response.json()

    # Six results outside the target cup should still inform the descriptive recent-form context.
    assert report["recent_team_context"]["available"] is True
    assert report["recent_team_context"]["teams"]["home"]["matches_used"] == 3
    assert report["recent_team_context"]["teams"]["away"]["matches_used"] == 3
    assert "FORME HISTORIQUE DES ÉQUIPES" in report["report_text"]
    assert "England · Premier League" in report["report_text"]
    # They must not be silently merged into the target competition's model sample.
    assert report["pre_match_analysis"]["status"] == "unavailable"
    assert "historique compatible insuffisant" in report["pre_match_analysis"]["reason"].lower()


def test_analyst_llm_prompt_receives_historical_context(monkeypatch):
    from backend.app import main

    received = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"message": {"content": "Réponse de test"}}

    def fake_post(url, json, timeout):
        received["payload"] = json
        return FakeResponse()

    monkeypatch.setattr(main.httpx, "post", fake_post)
    report = {
        "match": {"home_team": "Team Alpha", "away_team": "Team Beta"},
        "source_label": "test", "prediction": None,
        "pre_match_analysis": {"status": "unavailable", "reason": "échantillon insuffisant"},
        "markets": [], "limitations": [], "depth": "maximum", "behavior": "explain",
        "recent_team_context": {"available": True, "teams": {"home": {"form": "W D"}}},
        "report_text": "SECTION CONTEXTE HISTORIQUE TEST",
    }
    assert main.ask_ollama("Analyse la forme récente", report, []) == "Réponse de test"
    system_content = received["payload"]["messages"][0]["content"]
    assert "recent_team_context" in system_content
    assert "SECTION CONTEXTE HISTORIQUE TEST" in system_content
