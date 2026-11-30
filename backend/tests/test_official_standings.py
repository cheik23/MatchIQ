import json
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.tests.test_pre_match_prediction import make_app_with_fixture

# Le cache de test doit rester frais quel que soit le jour d'exécution de la CI.
FRESH_FETCHED_AT = (
    datetime.now(timezone.utc) - timedelta(hours=1)
).isoformat(timespec="seconds")

# Format réellement stocké par le script d'actualisation (football-data.org).
PAYLOAD = {
    "competition": {"code": "PL", "name": "Premier League"},
    "standings": [
        {
            "stage": "REGULAR_SEASON",
            "type": "TOTAL",
            "group": None,
            "table": [
                {
                    "position": 1,
                    "team": {"id": 50, "name": "Manchester City"},
                    "playedGames": 12, "won": 9, "draw": 3, "lost": 0,
                    "goalsFor": 30, "goalsAgainst": 12, "goalDifference": 18,
                    "points": 30, "form": "WWWDW",
                },
                {
                    "position": 2,
                    "team": {"id": 42, "name": "Arsenal"},
                    "playedGames": 12, "won": 8, "draw": 4, "lost": 0,
                    "goalsFor": 24, "goalsAgainst": 12, "goalDifference": 12,
                    "points": 28, "form": None,
                },
            ],
        }
    ],
}


def _seed(db_path: Path, fetched_at: str = FRESH_FETCHED_AT) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS matchiq_official_standings ("
            "competition_code TEXT PRIMARY KEY, competition_name TEXT NOT NULL, "
            "season TEXT NOT NULL, payload_json TEXT NOT NULL, fetched_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO matchiq_official_standings VALUES (?,?,?,?,?)",
            ("PL", "Premier League", "2026", json.dumps(PAYLOAD), fetched_at),
        )


def test_official_standings_are_exposed_from_local_cache():
    tmp = Path(tempfile.mkdtemp())
    client = make_app_with_fixture(tmp)
    _seed(tmp / "prediction.sqlite3")

    response = client.get("/api/rankings/official-standings?competition=Premier League")
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "API-Football"
    assert body["competition"] == "Premier League"
    assert [row["team"] for row in body["items"]] == ["Manchester City", "Arsenal"]
    first = body["items"][0]
    assert first["rank"] == 1
    assert (first["played"], first["wins"], first["draws"], first["losses"]) == (12, 9, 3, 0)
    assert (first["goals_for"], first["goals_against"], first["goal_difference"]) == (30, 12, 18)
    assert body["stale"] is False
    assert body["competitions"][0]["teams"] == 2


def test_official_standings_unknown_competition_lists_available():
    tmp = Path(tempfile.mkdtemp())
    client = make_app_with_fixture(tmp)
    _seed(tmp / "prediction.sqlite3")

    response = client.get("/api/rankings/official-standings?competition=Serie A")
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert detail["available"] == ["Premier League"]


def test_official_standings_catalog_without_competition():
    tmp = Path(tempfile.mkdtemp())
    client = make_app_with_fixture(tmp)
    _seed(tmp / "prediction.sqlite3")

    body = client.get("/api/rankings/official-standings").json()
    assert body["items"] == []
    assert body["competitions"] == [{
        "competition": "Premier League",
        "season": "2026",
        "fetched_at": FRESH_FETCHED_AT,
        "teams": 2,
        "age_hours": body["competitions"][0]["age_hours"],
        "stale": False,
    }]
    assert body["competitions"][0]["age_hours"] > 0
