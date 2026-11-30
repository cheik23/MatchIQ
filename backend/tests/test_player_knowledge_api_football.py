import json
import sqlite3

from backend.app.player_knowledge import ensure_schema
from backend.app.player_knowledge_api_football import (
    _normalise_season_metrics,
    _save_current_squad,
    _save_season_page,
)


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    ensure_schema(conn)
    return conn


def test_current_squad_is_marked_confirmed_and_stored():
    conn = _db()
    saved = _save_current_squad(
        conn,
        team_id=33,
        team_name="Manchester United",
        players=[{
            "id": 20319, "name": "N. Bishop", "position": "Goalkeeper",
            "number": 30, "photo": "https://example.invalid/player.png",
        }],
    )
    assert saved == 1
    row = conn.execute("SELECT * FROM players WHERE player_key='api_football:20319'").fetchone()
    membership = conn.execute("SELECT * FROM player_team_memberships").fetchone()
    assert row["entity_type"] == "player"
    assert membership["is_current_confirmed"] == 1
    assert membership["membership_status"] == "current_confirmed"
    conn.close()


def test_season_page_saves_structured_stats_with_provenance():
    conn = _db()
    rows = [{
        "player": {
            "id": 20319, "name": "N. Bishop", "firstname": "Nathan",
            "lastname": "Bishop", "birth": {"date": "2000-10-15", "country": "England"},
            "nationality": "England", "height": "185 cm", "weight": "75 kg",
            "photo": "https://example.invalid/player.png",
        },
        "statistics": [{
            "team": {"id": 33, "name": "Manchester United"},
            "league": {"id": 39, "name": "Premier League", "season": 2026},
            "games": {"appearences": 12, "lineups": 8, "minutes": 720, "rating": "7.1", "position": "Goalkeeper"},
            "goals": {"total": 0, "assists": 0, "saves": 35},
            "shots": {"total": 0, "on": 0},
            "passes": {"total": 200, "key": 0, "accuracy": "82"},
            "tackles": {"total": 0, "blocks": 0, "interceptions": 0},
            "duels": {"total": 2, "won": 2},
            "dribbles": {"attempts": 0, "success": 0},
            "fouls": {"drawn": 1, "committed": 0},
            "cards": {"yellow": 0, "red": 0},
            "penalty": {"scored": 0}, "offsides": 0,
        }],
    }]
    saved_players, saved_rows = _save_season_page(
        conn, rows=rows, league_id=39, league_name="Premier League", season=2026
    )
    assert saved_players == 1
    assert saved_rows == 1
    record = conn.execute("SELECT * FROM player_season_stats").fetchone()
    metrics = json.loads(record["metrics_json"])
    assert record["source"] == "api-football"
    assert metrics["appearances"] == 12
    assert metrics["minutes"] == 720
    assert metrics["saves"] == 35
    assert record["provenance"].startswith("API-Football")
    conn.close()


def test_missing_metrics_are_not_fabricated_as_zero():
    appearances, metrics = _normalise_season_metrics([{"games": {"appearences": 2}}])
    assert appearances == 2
    assert metrics["appearances"] == 2
    assert "goals" not in metrics
    assert "shots" not in metrics
