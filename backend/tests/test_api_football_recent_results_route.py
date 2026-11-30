from datetime import datetime, timedelta, timezone
import sqlite3

from fastapi.testclient import TestClient
import pytest

from backend.app import api_football_provider as provider
from backend.app.main import create_app, initialize_db

@pytest.fixture(autouse=True)
def _mock_quota_preflight(monkeypatch):
    monkeypatch.setattr(provider, "_quota_remaining", lambda: 100)
    monkeypatch.setattr(provider, "_today_attempt_count", lambda: 0)



def _result(match_id="api-football:991001", *, home_score=2, away_score=1, kickoff=None, status="FT"):
    kickoff = kickoff or (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    return {
        "id": match_id,
        "competition": "Angleterre · Premier League",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "kickoff": kickoff,
        "home_score": home_score,
        "away_score": away_score,
        "fixture_status": status,
        "data_source": "api_football",
    }


def _payload(items):
    return {
        "status": "ok",
        "source": "test provider",
        "window_start": "2026-10-28",
        "window_end": "2026-10-29",
        "days_requested": 2,
        "days_processed": 2,
        "network_requests_made": 0,
        "items": items,
        "failures": [],
    }


def test_recent_results_route_inserts_history_and_updates_unscored_current_match(tmp_path, monkeypatch):
    db = tmp_path / "recent-results.sqlite3"
    initialize_db(db)
    kickoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
               (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, NULL, NULL, 'api_football', ?)""",
            ("api-football:991001", "Angleterre · Premier League", "Arsenal", "Chelsea", kickoff, datetime.now(timezone.utc).isoformat()),
        )

    monkeypatch.setattr(provider, "fetch_api_football_results", lambda days_back=3: _payload([_result(kickoff=kickoff)]))
    client = TestClient(create_app(db))
    response = client.post("/api/sources/api-football/results/refresh?days_back=2")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["historical_inserted"] == 1
    assert body["current_matches_updated"] == 1
    with sqlite3.connect(db) as conn:
        current = conn.execute("SELECT home_score, away_score FROM matches WHERE id='api-football:991001'").fetchone()
        history = conn.execute("SELECT home_score, away_score, data_source FROM historical_matches").fetchall()
    assert current == (2, 1)
    assert history == [(2, 1, "api_football")]


def test_recent_results_route_preserves_conflicting_historical_score(tmp_path, monkeypatch):
    db = tmp_path / "score-conflict.sqlite3"
    initialize_db(db)
    kickoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO historical_matches
               (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ("history:espn:old", "Angleterre · Premier League", "Arsenal", "Chelsea", kickoff, 1, 1, "espn", datetime.now(timezone.utc).isoformat()),
        )

    monkeypatch.setattr(provider, "fetch_api_football_results", lambda days_back=3: _payload([_result(kickoff=kickoff, home_score=2, away_score=1)]))
    client = TestClient(create_app(db))
    response = client.post("/api/sources/api-football/results/refresh")

    assert response.status_code == 200, response.text
    assert response.json()["historical_inserted"] == 1
    assert response.json()["score_conflicts_preserved"] == 1
    with sqlite3.connect(db) as conn:
        scores = conn.execute("SELECT home_score, away_score FROM historical_matches ORDER BY data_source").fetchall()
    assert scores == [(2, 1), (1, 1)] or scores == [(1, 1), (2, 1)]


def test_recent_results_route_rejects_future_and_non_final_records(tmp_path, monkeypatch):
    db = tmp_path / "invalid-recent-results.sqlite3"
    initialize_db(db)
    future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    monkeypatch.setattr(
        provider,
        "fetch_api_football_results",
        lambda days_back=3: _payload([
            _result("api-football:future", kickoff=future),
            _result("api-football:not-final", status="NS"),
        ]),
    )
    client = TestClient(create_app(db))
    response = client.post("/api/sources/api-football/results/refresh")

    assert response.status_code == 200, response.text
    assert response.json()["valid_results"] == 0
    assert response.json()["invalid_records_skipped"] == 2
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0] == 0


def test_recent_results_route_rejects_days_back_outside_limit(tmp_path, monkeypatch):
    db = tmp_path / "days-limit.sqlite3"
    initialize_db(db)
    monkeypatch.setattr(provider, "fetch_api_football_results", lambda days_back=3: _payload([]))
    client = TestClient(create_app(db))
    response = client.post("/api/sources/api-football/results/refresh?days_back=8")
    assert response.status_code == 422

def test_recent_results_route_stops_when_quota_reserve_would_be_breached(tmp_path, monkeypatch):
    db = tmp_path / "quota-reserve.sqlite3"
    initialize_db(db)
    monkeypatch.setattr(provider, "_quota_remaining", lambda: 7)
    monkeypatch.setattr(
        provider,
        "fetch_api_football_results",
        lambda days_back=3: (_ for _ in ()).throw(AssertionError("fetch must not run")),
    )
    client = TestClient(create_app(db))
    response = client.post("/api/sources/api-football/results/refresh?days_back=3")
    assert response.status_code == 503
    assert response.json()["detail"]["reserve_required"] == 5


def test_recent_results_route_stops_when_local_daily_cap_would_be_exceeded(tmp_path, monkeypatch):
    db = tmp_path / "quota-local-cap.sqlite3"
    initialize_db(db)
    monkeypatch.setattr(provider, "_quota_remaining", lambda: 100)
    monkeypatch.setattr(provider, "_today_attempt_count", lambda: 18)
    monkeypatch.setattr(
        provider,
        "fetch_api_football_results",
        lambda days_back=3: (_ for _ in ()).throw(AssertionError("fetch must not run")),
    )
    client = TestClient(create_app(db))
    response = client.post("/api/sources/api-football/results/refresh?days_back=3")
    assert response.status_code == 429
    assert response.json()["detail"]["daily_local_cap"] == 20




def test_recent_results_route_corrects_existing_api_football_score_and_audits_change(tmp_path, monkeypatch):
    db = tmp_path / "api-score-correction.sqlite3"
    initialize_db(db)
    kickoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    now = datetime.now(timezone.utc).isoformat()
    fixture_id = "api-football:991101"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
               (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'api_football', ?)""",
            (fixture_id, "Angleterre · Premier League", "Arsenal", "Chelsea", kickoff, 2, 1, now),
        )
        conn.execute(
            """INSERT INTO historical_matches
               (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'api_football', ?)""",
            (f"history:{fixture_id}", "Angleterre · Premier League", "Arsenal", "Chelsea", kickoff, 1, 1, now),
        )

    monkeypatch.setattr(
        provider, "fetch_api_football_results",
        lambda days_back=3: _payload([_result(fixture_id, home_score=1, away_score=1, kickoff=kickoff)]),
    )
    client = TestClient(create_app(db))
    response = client.post("/api/sources/api-football/results/refresh?days_back=1")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["current_matches_updated"] == 1
    assert body["current_matches_corrected"] == 1
    assert body["score_corrections_logged"] == 1
    assert body["historical_duplicates_skipped"] == 1
    with sqlite3.connect(db) as conn:
        current = conn.execute(
            "SELECT home_score, away_score FROM matches WHERE id=?", (fixture_id,)
        ).fetchone()
        history = conn.execute(
            "SELECT home_score, away_score FROM historical_matches WHERE id=?",
            (f"history:{fixture_id}",),
        ).fetchone()
        audit = conn.execute(
            """SELECT match_id, previous_home_score, previous_away_score,
                      new_home_score, new_away_score, provider, fixture_status
               FROM match_score_audit"""
        ).fetchall()
    assert current == (1, 1)
    assert history == (1, 1)
    assert audit == [(fixture_id, 2, 1, 1, 1, "api_football", "FT")]


def test_recent_results_route_does_not_overwrite_other_provider_match(tmp_path, monkeypatch):
    db = tmp_path / "external-provider-protected.sqlite3"
    initialize_db(db)
    kickoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    fixture_id = "api-football:991102"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
               (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source)
               VALUES (?, ?, ?, ?, ?, 0, 0, 'espn')""",
            (fixture_id, "Angleterre · Premier League", "Arsenal", "Chelsea", kickoff),
        )

    monkeypatch.setattr(
        provider, "fetch_api_football_results",
        lambda days_back=3: _payload([_result(fixture_id, home_score=2, away_score=1, kickoff=kickoff)]),
    )
    client = TestClient(create_app(db))
    response = client.post("/api/sources/api-football/results/refresh?days_back=1")

    assert response.status_code == 200, response.text
    assert response.json()["current_matches_other_sources_preserved"] == 1
    with sqlite3.connect(db) as conn:
        current = conn.execute(
            "SELECT home_score, away_score, data_source FROM matches WHERE id=?",
            (fixture_id,),
        ).fetchone()
        audit_count = conn.execute("SELECT COUNT(*) FROM match_score_audit").fetchone()[0]
    assert current == (0, 0, "espn")
    assert audit_count == 0


def test_recent_results_route_is_idempotent_after_score_correction(tmp_path, monkeypatch):
    db = tmp_path / "api-score-correction-idempotent.sqlite3"
    initialize_db(db)
    kickoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    fixture_id = "api-football:991103"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """INSERT INTO matches
               (id, competition, home_team, away_team, kickoff, home_score, away_score, data_source)
               VALUES (?, ?, ?, ?, ?, 2, 1, 'api_football')""",
            (fixture_id, "Angleterre · Premier League", "Arsenal", "Chelsea", kickoff),
        )

    monkeypatch.setattr(
        provider, "fetch_api_football_results",
        lambda days_back=3: _payload([_result(fixture_id, home_score=1, away_score=1, kickoff=kickoff)]),
    )
    client = TestClient(create_app(db))
    first = client.post("/api/sources/api-football/results/refresh?days_back=1")
    second = client.post("/api/sources/api-football/results/refresh?days_back=1")

    assert first.status_code == 200, first.text
    assert first.json()["current_matches_corrected"] == 1
    assert second.status_code == 200, second.text
    assert second.json()["current_matches_unchanged"] == 1
    assert second.json()["current_matches_corrected"] == 0
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM match_score_audit").fetchone()[0] == 1
        assert conn.execute(
            "SELECT home_score, away_score FROM matches WHERE id=?", (fixture_id,)
        ).fetchone() == (1, 1)
