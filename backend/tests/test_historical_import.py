import importlib
import sqlite3

from fastapi.testclient import TestClient

main_module = importlib.import_module("backend.app.main")


def _fixture(match_id, kickoff, home_score, away_score):
    return {
        "id": f"openligadb-bl1-{match_id}",
        "competition": "Bundesliga",
        "home_team": "Team Alpha",
        "away_team": "Team Beta",
        "kickoff": kickoff,
        "home_score": home_score,
        "away_score": away_score,
        "data_source": "openligadb",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }


def test_history_import_stores_only_completed_past_matches(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"

    def fake_fetch(shortcut, season):
        if season == 2024:
            return [
                _fixture("finished", "2024-04-14T15:30:00+00:00", 2, 1),
                _fixture("unplayed", "2024-04-20T15:30:00+00:00", None, None),
            ]
        return [
            _fixture("future", "2027-04-14T15:30:00+00:00", 3, 0),
        ]

    monkeypatch.setattr(
        main_module, "fetch_openligadb_season_matches", fake_fetch
    )
    client = TestClient(main_module.create_app(db_path))

    response = client.post(
        "/api/sources/openligadb/import-history",
        json={"league_shortcuts": ["bl1"], "seasons": [2024, 2025]},
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["successful_combinations"] == 2
    assert data["matches_upserted"] == 1
    assert data["skipped_without_final_score"] == 1
    assert data["skipped_invalid_or_future"] == 1

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0] == 1
        # L'import historique ne pollue pas le calendrier courant.
        assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 0


def test_history_import_rejects_out_of_range_season(tmp_path):
    client = TestClient(main_module.create_app(tmp_path / "invalid.sqlite3"))
    response = client.post(
        "/api/sources/openligadb/import-history",
        json={"league_shortcuts": ["bl1"], "seasons": [1800]},
    )
    assert response.status_code == 422


def test_history_summary_reports_empty_database(tmp_path):
    client = TestClient(main_module.create_app(tmp_path / "empty.sqlite3"))
    response = client.get("/api/history/summary")
    assert response.status_code == 200
    assert response.json()["count"] == 0
