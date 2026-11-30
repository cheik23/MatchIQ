"""Traçabilité live : création, immutabilité, règlement, métriques.

Ces tests utilisent une base temporaire isolée (jamais la base réelle) et un
match de test dont le coup d'envoi est futur, pour ne jamais polluer le journal.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app.v2.db import connect
from backend.app.v2.journal import (
    fixture_key,
    journal_summary,
    record_predictions,
    settle_fixture,
    settle_all_finished,
)

FAMILY = "england premier league"
COMPETITION = "Angleterre · Premier League"


def _seed(tmp_path):
    from backend.app.main import create_app

    db = tmp_path / "live.sqlite3"
    app = create_app(db)
    now = datetime.now(timezone.utc)
    kickoff = (now + timedelta(days=3)).isoformat()
    with connect(db) as conn:
        for team_id, name in (
            ("england-premier-league:arsenal", "arsenal"),
            ("england-premier-league:chelsea", "chelsea"),
        ):
            conn.execute(
                "INSERT OR REPLACE INTO teams(team_id, canonical_name, country, created_at, updated_at) "
                "VALUES (?,?,?,?,?)",
                (team_id, name, "england", now.isoformat(), now.isoformat()),
            )
            conn.execute(
                "INSERT OR IGNORE INTO team_aliases(alias_key, raw_label, team_id, competition_id, "
                "evidence, confidence, created_at) VALUES (?,?,?,?,?,?,?)",
                (name, name, team_id, FAMILY, "test", 1.0, now.isoformat()),
            )
        # 40 résultats synthétiques de test, tous antérieurs au coup d'envoi.
        for i in range(40):
            day = (now - timedelta(days=120 - i * 2)).isoformat()
            home, away = (("Arsenal", "Chelsea") if i % 2 == 0 else ("Chelsea", "Arsenal"))
            conn.execute(
                "INSERT INTO historical_matches(competition, home_team, away_team, kickoff, "
                "home_score, away_score, data_source, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (COMPETITION, home, away, day, 2 if home == "Arsenal" else 1,
                 1 if home == "Arsenal" else 2, "test", now.isoformat()),
            )
        conn.execute(
            "INSERT INTO matches(id, competition, home_team, away_team, kickoff, home_score, "
            "away_score, data_source, updated_at) VALUES ('TEST-LIVE-1',?,?,?,?,NULL,NULL,'test',?)",
            (COMPETITION, "Arsenal", "Chelsea", kickoff, now.isoformat()),
        )
        conn.commit()
    return app, db, kickoff


def _predictions(db):
    with connect(db) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM predictions WHERE match_id='TEST-LIVE-1' ORDER BY market"
        )]


def test_live_prediction_is_logged_then_settled_and_never_rewritten(tmp_path):
    app, db, kickoff = _seed(tmp_path)
    client = TestClient(app)

    first = client.get("/api/predictions/pre-match/TEST-LIVE-1")
    assert first.status_code == 200, first.text
    payload = first.json()
    assert "unified_context" in payload
    model = payload.get("model") or {}
    assert model.get("version") or model.get("name")

    rows = _predictions(db)
    assert len(rows) == 6, [r["market"] for r in rows]
    markets = {r["market"] for r in rows}
    assert {"home_win", "draw", "away_win", "over_1_5", "over_2_5", "btts_yes"} == markets
    # Tout ce qui doit être tracé l'est, avec la probabilité réellement servie.
    for row in rows:
        assert row["model_version"]
        assert row["mode"] is not None
        assert row["inputs_cutoff"]
        assert row["is_backtest"] == 0
        assert 0 < row["probability_raw"] < 1
    home = payload["market_probabilities"]["home_win"]
    stored = next(r for r in rows if r["market"] == "home_win")
    assert stored["probability_raw"] == pytest.approx(home, abs=1e-9)

    # Rejouer l'analyse ne crée pas de doublon et ne modifie pas la probabilité.
    again = client.get("/api/predictions/pre-match/TEST-LIVE-1")
    assert again.status_code == 200
    rows_again = _predictions(db)
    assert len(rows_again) == 6
    assert next(r for r in rows_again if r["market"] == "home_win")["probability_raw"] == pytest.approx(
        stored["probability_raw"]
    )

    # Le coup d'envoi passe : plus aucune prédiction n'est acceptée.
    with connect(db) as conn:
        conn.execute(
            "UPDATE matches SET kickoff=? WHERE id='TEST-LIVE-1'",
            ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),),
        )
        conn.commit()
    refused = client.get("/api/predictions/pre-match/TEST-LIVE-1")
    assert refused.status_code == 409
    assert len(_predictions(db)) == 6

    # Résultat final importé, puis règlement des marchés.
    with connect(db) as conn:
        conn.execute("UPDATE matches SET home_score=2, away_score=1 WHERE id='TEST-LIVE-1'")
        conn.commit()
    settled = client.post("/api/v2/journal/settle")
    assert settled.status_code == 200
    assert settled.json()["settled"] == 6

    summary = client.get("/api/v2/journal").json()["summary"]
    assert summary["predictions"] == 6
    assert summary["settled"] == 6
    assert summary["pending"] == 0
    assert summary["accuracy"] is not None
    assert summary["brier"] is not None
    assert summary["by_market"]

    # Les probabilités d'origine n'ont pas été réécrites par le règlement.
    assert _predictions(db)[0]["probability_raw"] == next(
        r for r in rows if r["market"] == _predictions(db)[0]["market"]
    )["probability_raw"]

    # Règlement idempotent : aucun doublon d'issue.
    assert client.post("/api/v2/journal/settle").json()["settled"] == 0
    with connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM prediction_outcomes WHERE fixture_key=?",
            (fixture_key({"competition": COMPETITION, "home_team": "Arsenal",
                          "away_team": "Chelsea", "kickoff": kickoff}),),
        ).fetchone()[0] == 6


def test_journal_summary_aggregates_entire_history_unless_limit_is_explicit():
    import sqlite3

    from backend.app.v2.journal import journal_summary

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE predictions (
            prediction_id TEXT PRIMARY KEY,
            market TEXT NOT NULL,
            probability_raw REAL NOT NULL,
            created_at TEXT NOT NULL,
            is_backtest INTEGER NOT NULL
        );
        CREATE TABLE prediction_outcomes (
            prediction_id TEXT PRIMARY KEY,
            settled INTEGER NOT NULL,
            brier REAL,
            log_loss REAL
        );
    """)

    predictions = [
        (f"p{index:05d}", "home_win", 0.6, f"2026-11-01T{index:05d}+00:00", 0)
        for index in range(5001)
    ]
    conn.executemany("INSERT INTO predictions VALUES (?,?,?,?,?)", predictions)
    outcomes = [
        (f"p{index:05d}", index % 2, 0.2, 0.4)
        for index in range(5000)
    ]
    conn.executemany("INSERT INTO prediction_outcomes VALUES (?,?,?,?)", outcomes)
    conn.commit()

    full = journal_summary(conn)
    assert full["predictions"] == 5001
    assert full["settled"] == 5000
    assert full["pending"] == 1
    assert full["correct"] == 2500
    assert full["accuracy"] == pytest.approx(0.5)
    assert full["brier"] == pytest.approx(0.2)
    assert full["log_loss"] == pytest.approx(0.4)
    assert full["scope"] == "all"
    assert full["by_market"]["home_win"]["n"] == 5000

    recent = journal_summary(conn, limit=5000)
    assert recent["predictions"] == 5000
    assert recent["scope"] == "latest"
    assert recent["limit"] == 5000

    conn.close()

def test_record_predictions_refuses_live_prediction_after_kickoff(tmp_path):
    from backend.app.main import create_app

    db = tmp_path / "guard.sqlite3"
    create_app(db)
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    match = {"id": "X", "competition": "Test", "home_team": "A", "away_team": "B", "kickoff": past}
    prediction = {
        "market_probabilities": {"home_win": 0.5, "draw": 0.3, "away_win": 0.2},
        "market_labels": {},
        "model": {"version": "test"},
    }
    with connect(db) as conn:
        written = record_predictions(conn, match, prediction, is_backtest=False)
        assert written == 0
        assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == 0
        # En backtest, l'écriture reste possible (match déjà joué).
        assert record_predictions(conn, match, prediction, is_backtest=True) == 3


def test_settle_fixture_is_idempotent_and_keeps_probabilities(tmp_path):
    from backend.app.main import create_app

    db = tmp_path / "settle.sqlite3"
    create_app(db)
    now = datetime.now(timezone.utc)
    match = {
        "id": "S1", "competition": "Test", "home_team": "A", "away_team": "B",
        "kickoff": (now + timedelta(hours=2)).isoformat(),
    }
    prediction = {
        "market_probabilities": {
            "home_win": 0.55, "draw": 0.25, "away_win": 0.20,
            "over_2_5": 0.6, "btts_yes": 0.5,
        },
        "market_labels": {},
        "model": {"version": "test"},
    }
    with connect(db) as conn:
        record_predictions(conn, match, prediction, is_backtest=False)
        assert settle_fixture(conn, match, 3, 1) == 5
        original_settled_at = {
            r["prediction_id"]: r["settled_at"]
            for r in conn.execute(
                "SELECT prediction_id, settled_at FROM prediction_outcomes"
            )
        }
        assert settle_fixture(conn, match, 3, 1) == 5  # marchés évaluables, sans réécriture
        assert {
            r["prediction_id"]: r["settled_at"]
            for r in conn.execute(
                "SELECT prediction_id, settled_at FROM prediction_outcomes"
            )
        } == original_settled_at
        stored = {
            r["market"]: r["probability_raw"]
            for r in conn.execute("SELECT market, probability_raw FROM predictions")
        }
        assert stored["home_win"] == pytest.approx(0.55)
        assert stored["over_2_5"] == pytest.approx(0.6)
        summary = journal_summary(conn)
        assert summary["settled"] == 5
        # 3-1 : victoire domicile, +2,5 et BTTS gagnent ; nul et victoire
        # extérieure perdent => 3 marchés corrects sur 5.
        assert summary["accuracy"] == pytest.approx(3 / 5)


def test_settle_all_finished_recovers_partially_settled_fixture(tmp_path):
    app, db, kickoff = _seed(tmp_path)
    client = TestClient(app)
    response = client.get("/api/predictions/pre-match/TEST-LIVE-1")
    assert response.status_code == 200, response.text

    with connect(db) as conn:
        predictions = conn.execute(
            "SELECT prediction_id, fixture_key FROM predictions "
            "WHERE match_id='TEST-LIVE-1' ORDER BY market"
        ).fetchall()
        assert len(predictions) == 6

        # Simule une interruption après l'écriture d'une seule issue.
        settled_at = "2026-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO prediction_outcomes "
            "(prediction_id, fixture_key, home_score, away_score, settled, brier, log_loss, settled_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (predictions[0]["prediction_id"], predictions[0]["fixture_key"],
             2, 1, 1, 0.1, 0.2, settled_at),
        )
        conn.execute(
            "UPDATE matches SET kickoff=?, home_score=2, away_score=1 "
            "WHERE id='TEST-LIVE-1'",
            ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),),
        )
        conn.commit()

        stats = settle_all_finished(conn)
        assert stats == {"fixtures": 1, "settled": 5, "unresolved": 0}

        outcomes = conn.execute(
            "SELECT prediction_id, settled_at FROM prediction_outcomes "
            "WHERE fixture_key=?",
            (predictions[0]["fixture_key"],),
        ).fetchall()
        assert len(outcomes) == 6
        existing = next(
            row for row in outcomes
            if row["prediction_id"] == predictions[0]["prediction_id"]
        )
        assert existing["settled_at"] == settled_at

        # Un second passage ne réécrit aucune issue déjà enregistrée.
        assert settle_all_finished(conn) == {
            "fixtures": 0, "settled": 0, "unresolved": 0
        }

