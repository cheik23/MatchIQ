import importlib
import sqlite3
from fastapi.testclient import TestClient

main_module = importlib.import_module("backend.app.main")
provider = importlib.import_module("backend.app.openfootball_provider")


def test_normalize_openfootball_full_time_score():
    row, reason = provider.normalize_history_match(
        "2024-25",
        "en.1.json",
        "Premier League",
        {
            "date": "2024-09-01",
            "time": "16:00",
            "team1": "Arsenal",
            "team2": "Chelsea",
            "score": {"ft": [2, 1], "ht": [0, 1]},
        },
    )
    assert reason is None
    assert row["home_score"] == 2
    assert row["away_score"] == 1
    assert row["data_source"] == "openfootball"
    assert row["id"].startswith("openfootball-history:")


def test_normalize_openfootball_alternative_score_list():
    row, reason = provider.normalize_history_match(
        "2025-26",
        "it.1.json",
        "Serie A",
        {
            "date": "2025-09-14",
            "team1": "Roma",
            "team2": "Milan",
            "score": [0, 0],
        },
    )
    assert reason is None
    assert row["home_score"] == 0
    assert row["away_score"] == 0
    assert row["kickoff"] == "2025-09-14"


def test_normalize_openfootball_skips_missing_final_score():
    row, reason = provider.normalize_history_match(
        "2025-26",
        "fr.1.json",
        "Ligue 1",
        {
            "date": "2025-09-14",
            "team1": "Lyon",
            "team2": "Lille",
            "score": {"ht": [0, 0]},
        },
    )
    assert row is None
    assert reason == "missing_final_score"


def test_history_route_imports_finished_results_without_calendar_pollution(
    tmp_path, monkeypatch
):
    db = tmp_path / "history.sqlite3"

    monkeypatch.setattr(
        provider,
        "fetch_openfootball_history",
        lambda seasons, competitions: {
            "requested_files": 5,
            "successful_files": 5,
            "raw_matches_received": 3,
            "matches": [
                {
                    "id": "openfootball-history:finished",
                    "competition": "Angleterre · Premier League",
                    "home_team": "Arsenal",
                    "away_team": "Chelsea",
                    "kickoff": "2024-09-01T15:00:00+00:00",
                    "home_score": 2,
                    "away_score": 1,
                    "data_source": "openfootball",
                },
                {
                    "id": "openfootball-history:future",
                    "competition": "Angleterre · Premier League",
                    "home_team": "Team C",
                    "away_team": "Team D",
                    "kickoff": "2099-09-01T15:00:00+00:00",
                    "home_score": 1,
                    "away_score": 0,
                    "data_source": "openfootball",
                },
            ],
            "skipped_without_final_score": 1,
            "skipped_invalid": 0,
            "failures": [],
        },
    )

    client = TestClient(main_module.create_app(db))
    response = client.post(
        "/api/sources/openfootball/import-history",
        json={"seasons": ["2023-24"]},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["matches_upserted"] == 1
    assert result["skipped_future"] == 1

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 0


def test_history_route_skips_cross_source_duplicates(tmp_path, monkeypatch):
    db = tmp_path / "dedupe.sqlite3"
    main_module.initialize_db(db)
    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO historical_matches
            (id, competition, home_team, away_team, kickoff, home_score,
             away_score, data_source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "openligadb:existing", "Premier League", "Arsenal", "Chelsea",
                "2024-09-01T15:00:00+00:00", 2, 1, "openligadb",
                "2024-09-02T00:00:00+00:00",
            ),
        )

    monkeypatch.setattr(
        provider,
        "fetch_openfootball_history",
        lambda seasons, competitions: {
            "requested_files": 5,
            "successful_files": 5,
            "raw_matches_received": 1,
            "matches": [{
                "id": "openfootball-history:duplicate",
                "competition": "Angleterre · Premier League",
                "home_team": "Arsenal",
                "away_team": "Chelsea",
                "kickoff": "2024-09-01T15:00:00+00:00",
                "home_score": 2,
                "away_score": 1,
                "data_source": "openfootball",
            }],
            "skipped_without_final_score": 0,
            "skipped_invalid": 0,
            "failures": [],
        },
    )

    client = TestClient(main_module.create_app(db))
    response = client.post(
        "/api/sources/openfootball/import-history",
        json={"seasons": ["2023-24"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["skipped_duplicate"] == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0] == 1


def test_normalize_netherlands_and_portugal_historical_scores():
    cases = [
        (
            "nl.1.json",
            "Eredivisie",
            "Pays-Bas",
            "Ajax",
            "PSV",
        ),
        (
            "pt.1.json",
            "Primeira Liga",
            "Portugal",
            "Sporting CP",
            "Benfica",
        ),
    ]

    for filename, league, country, home, away in cases:
        row, reason = provider.normalize_history_match(
            "2024-25",
            filename,
            league,
            {
                "date": "2025-03-02",
                "time": "14:00",
                "team1": home,
                "team2": away,
                "score": {"ft": [2, 1], "ht": [1, 0]},
            },
        )
        assert reason is None, (filename, reason)
        assert row is not None
        assert row["competition"] == f"{country} · {league}"
        assert row["home_score"] == 2
        assert row["away_score"] == 1
        assert row["data_source"] == "openfootball"


def test_history_route_accepts_netherlands_and_portugal_codes(
    tmp_path, monkeypatch
):
    captured = {}

    def fake_fetch(seasons, competitions):
        captured["seasons"] = seasons
        captured["competitions"] = competitions
        return {
            "requested_files": 2,
            "successful_files": 2,
            "raw_matches_received": 0,
            "matches": [],
            "skipped_without_final_score": 0,
            "skipped_invalid": 0,
            "skipped_future": 0,
            "failures": [],
        }

    monkeypatch.setattr(provider, "fetch_openfootball_history", fake_fetch)
    client = TestClient(main_module.create_app(tmp_path / "nl_pt.sqlite3"))

    response = client.post(
        "/api/sources/openfootball/import-history",
        json={
            "seasons": ["2024-25"],
            "competitions": ["nl.1", "pt.1"],
        },
    )

    assert response.status_code == 200, response.text
    assert captured["competitions"] == ["nl.1", "pt.1"]
    assert response.json()["competitions"] == ["nl.1", "pt.1"]


def test_brazil_serie_a_is_in_history_competition_catalog():
    from backend.app.openfootball_provider import HISTORY_COMPETITIONS

    assert HISTORY_COMPETITIONS["br.1"] == "Brasileiro Série A"
