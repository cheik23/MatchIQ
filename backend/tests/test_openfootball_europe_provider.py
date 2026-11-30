import importlib
import sqlite3
from datetime import datetime, timezone

from fastapi.testclient import TestClient

provider = importlib.import_module("backend.app.openfootball_europe_provider")
main_module = importlib.import_module("backend.app.main")


def test_normalize_greek_history_uses_local_timezone_and_final_score():
    row, reason = provider.normalize_europe_history_match(
        "greece",
        "2018-19",
        "gr1",
        {
            "date": "2018-08-25",
            "time": "19:15",
            "team1": "Panetolikos",
            "team2": "Atromitos",
            "score": {"ht": [1, 1], "ft": [1, 2]},
        },
    )
    assert reason is None
    assert row is not None
    assert row["competition"] == "Grèce · Super League"
    assert row["kickoff"] == "2018-08-25T16:15:00+00:00"
    assert row["home_score"] == 1
    assert row["away_score"] == 2
    assert row["data_source"] == "openfootball-europe"


def test_normalize_europe_history_skips_missing_final_score():
    row, reason = provider.normalize_europe_history_match(
        "scotland",
        "2018-19",
        "sco1",
        {
            "date": "2018-08-10",
            "time": "19:45",
            "team1": "Celtic",
            "team2": "Hearts",
            "score": {"ht": [0, 0]},
        },
    )
    assert row is None
    assert reason == "missing_final_score"


def test_fetch_europe_history_reads_catalog_and_normalizes(monkeypatch):
    monkeypatch.setattr(
        provider,
        "list_europe_catalog_files",
        lambda: [{
            "country": "greece",
            "season": "2018-19",
            "code": "gr1",
            "filename": "greece_2018-19_gr1.json",
            "url": "https://openfootball.github.io/europe/greece_2018-19_gr1.json",
        }],
    )
    monkeypatch.setattr(
        provider,
        "_request_json",
        lambda url: {
            "name": "Greek Super League 2018/19",
            "matches": [{
                "date": "2018-08-25",
                "time": "19:15",
                "team1": "Panetolikos",
                "team2": "Atromitos",
                "score": {"ht": [1, 1], "ft": [1, 2]},
            }],
        },
    )

    result = provider.fetch_openfootball_europe_history(
        ["2018-19"], ["greece"]
    )
    assert result["requested_files"] == 1
    assert result["successful_files"] == 1
    assert len(result["matches"]) == 1
    assert result["matches"][0]["home_score"] == 1
    assert result["matches"][0]["away_score"] == 2


def test_europe_history_route_imports_history_without_calendar_pollution(
    tmp_path, monkeypatch
):
    db = tmp_path / "europe-history.sqlite3"

    monkeypatch.setattr(
        provider,
        "fetch_openfootball_europe_history",
        lambda seasons, countries: {
            "catalog_files_found": 207,
            "requested_combinations": 1,
            "requested_files": 1,
            "successful_files": 1,
            "raw_matches_received": 2,
            "matches": [
                {
                    "id": "openfootball-europe-history:finished",
                    "competition": "Grèce · Super League",
                    "home_team": "Panetolikos",
                    "away_team": "Atromitos",
                    "kickoff": "2018-08-25T16:15:00+00:00",
                    "home_score": 1,
                    "away_score": 2,
                    "data_source": "openfootball-europe",
                },
                {
                    "id": "openfootball-europe-history:future",
                    "competition": "Grèce · Super League",
                    "home_team": "Team C",
                    "away_team": "Team D",
                    "kickoff": "2099-08-25T16:15:00+00:00",
                    "home_score": 1,
                    "away_score": 0,
                    "data_source": "openfootball-europe",
                },
            ],
            "skipped_without_final_score": 0,
            "skipped_invalid": 0,
            "skipped_duplicate_in_source": 0,
            "missing_combinations": [],
            "failures": [],
            "countries": ["greece"],
            "seasons": ["2018-19"],
        },
    )

    client = TestClient(main_module.create_app(db))
    response = client.post(
        "/api/sources/openfootball/europe/import-history",
        json={"countries": ["greece"], "seasons": ["2018-19"]},
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["matches_upserted"] == 1
    assert result["skipped_future"] == 1

    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM historical_matches"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM matches"
        ).fetchone()[0] == 0


def test_europe_import_route_is_protected_in_public_mode(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MATCHIQ_PUBLIC_MODE", "1")
    client = TestClient(main_module.create_app(tmp_path / "public.sqlite3"))

    response = client.post(
        "/api/sources/openfootball/europe/import-history",
        json={"countries": ["greece"], "seasons": ["2018-19"]},
    )
    assert response.status_code == 403
