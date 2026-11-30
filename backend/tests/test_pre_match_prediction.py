import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from backend.app.main import create_app


def make_app_with_fixture(tmp_path, scored=False, no_history=False):
    db = tmp_path / "prediction.sqlite3"
    app = create_app(db)
    now = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)

    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
            (id, competition, home_team, away_team, kickoff, home_score,
             away_score, data_source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "future-1", "Europe · Bundesliga", "Team Alpha", "Team Beta",
                now.isoformat(), 1 if scored else None, 0 if scored else None,
                "espn", now.isoformat(),
            ),
        )

        if not no_history:
            for i in range(24):
                kickoff = (datetime(2025, 1, 1, tzinfo=timezone.utc)
                           + timedelta(days=i * 12))
                if i % 2 == 0:
                    home, away = "Team Alpha", f"Other {i}"
                    hs, aws = (2 if i % 3 else 1), (i % 2)
                else:
                    home, away = f"Other {i}", "Team Beta"
                    hs, aws = (1 if i % 3 else 0), (2 if i % 4 else 1)

                conn.execute(
                    """INSERT INTO historical_matches
                    (id, competition, home_team, away_team, kickoff, home_score,
                     away_score, data_source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        f"history-{i}", "1. Fußball-Bundesliga 2024/2025",
                        home, away, kickoff.isoformat(), hs, aws, "openligadb",
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
    return TestClient(app)


def test_pre_match_route_calculates_probabilities_from_history(tmp_path):
    client = make_app_with_fixture(tmp_path)
    response = client.get("/api/predictions/pre-match/future-1")

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["model"]["historical_results_used"] >= 20
    assert data["model"]["expected_goals_home"] > 0
    assert data["model"]["expected_goals_away"] > 0
    assert abs(
        data["market_probabilities"]["home_win"]
        + data["market_probabilities"]["draw"]
        + data["market_probabilities"]["away_win"] - 1
    ) < 0.002
    assert data["betting_assessment"]["status"] == "odds_missing"
    assert data["betting_assessment"]["action"] == "NO_VALUE_BET_RECOMMENDATION"


def test_pre_match_route_refuses_already_scored_match(tmp_path):
    client = make_app_with_fixture(tmp_path, scored=True)
    response = client.get("/api/predictions/pre-match/future-1")
    assert response.status_code == 409


def test_pre_match_route_refuses_without_compatible_history(tmp_path):
    client = make_app_with_fixture(tmp_path, no_history=True)
    response = client.get("/api/predictions/pre-match/future-1")
    assert response.status_code == 422
    assert "Historique compatible insuffisant" in response.json()["detail"]


def test_pre_match_exposes_broad_goal_market_catalogue(tmp_path):
    client = make_app_with_fixture(tmp_path)
    response = client.get("/api/predictions/pre-match/future-1")
    assert response.status_code == 200, response.text
    data = response.json()

    probs = data["market_probabilities"]
    assert "over_0_5" in probs and "under_4_5" in probs
    assert "home_goals_over_1_5" in probs
    assert "away_goals_under_2_5" in probs
    assert "home_win_to_nil" in probs
    assert len(data["scoreline_probabilities"]) == 12
    assert abs(sum(x["probability"] for x in data["scoreline_probabilities"]) - 1) < 0.3
    assert len(data["european_handicaps"]) > 0
    assert len(data["asian_handicaps"]) > 0
    assert len(data["bet_builder_candidates"]) >= 4


def test_asian_handicap_probabilities_sum_to_one(tmp_path):
    client = make_app_with_fixture(tmp_path)
    response = client.get("/api/predictions/pre-match/future-1")
    assert response.status_code == 200, response.text
    data = response.json()

    quarter_line = next(
        item for item in data["asian_handicaps"]
        if item["team_side"] == "home" and item["handicap"] == -0.75
    )
    outcomes = quarter_line["outcomes"]
    assert abs(sum(outcomes.values()) - 1) < 0.002
    assert set(outcomes) == {"win", "half_win", "push", "half_loss", "loss"}


def test_unavailable_markets_are_explicitly_marked(tmp_path):
    client = make_app_with_fixture(tmp_path)
    response = client.get("/api/predictions/pre-match/future-1")
    assert response.status_code == 200, response.text
    groups = response.json()["market_catalog"]["unavailable"]
    categories = {group["category"] for group in groups}
    assert "buteurs" in categories
    assert "statistiques_de_match" in categories
    assert all(group["available"] is False for group in groups)
