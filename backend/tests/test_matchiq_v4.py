from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.v4 import decisions, health, model_performance, odds_movement, risk, sensitivity


def _memory() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE matches (
          id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT,
          kickoff TEXT, home_score INTEGER, away_score INTEGER,
          data_source TEXT, updated_at TEXT
        );
        CREATE TABLE historical_matches (id TEXT PRIMARY KEY);
        CREATE TABLE matchiq_odds_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, bookmaker TEXT,
          market TEXT, line TEXT, selection TEXT, odd REAL, captured_at TEXT, kind TEXT
        );
        CREATE TABLE matchiq_manual_odds (id INTEGER PRIMARY KEY);
        CREATE TABLE lineups (id INTEGER PRIMARY KEY);
        CREATE TABLE availability_events (id INTEGER PRIMARY KEY);
        CREATE TABLE prediction_outcomes (prediction_id TEXT PRIMARY KEY);
        CREATE TABLE players (player_key TEXT PRIMARY KEY, canonical_team_id TEXT);
        CREATE TABLE player_match_stats (
          competition_name TEXT, player_key TEXT
        );
        """
    )
    return conn


def test_sensitivity_anchors_the_audited_probability_and_explains_legacy_value():
    grid = sensitivity.sensitivity_grid(0.266574, 4.69)
    row = next(
        item for item in grid["rows"]
        if item["probability_delta"] == -0.03 and item["odd_delta"] == -0.15
    )
    assert row["probability"] == pytest.approx(0.236574, abs=1e-6)
    assert row["expected_value_percent"] == pytest.approx(7.4046, abs=1e-3)
    legacy = sensitivity.explain_legacy_discrepancy(0.266574, 0.261043, 4.69)
    assert legacy["audited_ev_percent"] == pytest.approx(7.4046, abs=1e-3)
    assert legacy["legacy_ev_percent"] == pytest.approx(4.8935, abs=1e-3)


def test_risk_caps_a_positive_edge_and_refuses_negative_edge():
    good = risk.propose_stake(0.55, 2.1, 1000, max_risk=0.02)
    assert good["allowed"] is True
    assert good["stake"] == pytest.approx(20.0)
    assert good["max_risk_percent"] == 2.0
    bad = risk.propose_stake(0.40, 2.0, 1000)
    assert bad["allowed"] is False
    assert bad["stake"] == 0.0
    assert "esperance_insuffisante" in bad["reasons"]
    assert bad["execution"] == "manual_only"


def test_portfolio_and_drawdown_are_controls_not_bets():
    portfolio = risk.portfolio_risk([20, 15], 1000, max_total=0.05)
    assert portfolio["allowed"] is True
    assert portfolio["total_risk_percent"] == pytest.approx(3.5)
    assert risk.portfolio_risk([60, 60], 1000)["allowed"] is False
    dd = risk.drawdown([100, 120, 90, 130])
    assert dd["max_drawdown_percent"] == pytest.approx(25.0)
    assert dd["alert"] is True


def test_odds_movement_does_not_call_a_live_price_a_closing_price():
    conn = _memory()
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    kickoff = (now + timedelta(hours=2)).isoformat()
    conn.execute(
        "INSERT INTO matches VALUES ('m1','League','A','B',?,NULL,NULL,'test',?)",
        (kickoff, now.isoformat()),
    )
    for captured, odd in [
        (now - timedelta(hours=3), 2.10),
        (now - timedelta(hours=1), 2.00),
    ]:
        conn.execute(
            "INSERT INTO matchiq_odds_snapshots(match_id,bookmaker,market,line,selection,odd,captured_at,kind) "
            "VALUES ('m1','Book','Match Winner',NULL,'home',?,?,'prematch')",
            (odd, captured.isoformat()),
        )
    report = odds_movement.movement_for_match(conn, "m1", now=now)
    item = report["movements"][0]
    assert item["opening_odd"] == 2.10
    assert item["latest_odd"] == 2.00
    assert item["direction"] == "shortening"
    assert item["closing_odd"] is None
    assert report["closing_available"] == 0
    assert report["best_current"]["home"]["odd"] == 2.00


def test_clv_requires_a_real_pre_kickoff_closing_price():
    conn = _memory()
    now = datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc)
    kickoff = (now - timedelta(hours=1)).isoformat()
    conn.execute(
        "INSERT INTO matches VALUES ('m1','League','A','B',?,2,0,'test',?)",
        (kickoff, now.isoformat()),
    )
    for captured, odd in [
        (now - timedelta(hours=5), 2.20),
        (now - timedelta(hours=2), 2.00),
        (now + timedelta(minutes=10), 1.70),
    ]:
        conn.execute(
            "INSERT INTO matchiq_odds_snapshots(match_id,bookmaker,market,line,selection,odd,captured_at,kind) "
            "VALUES ('m1','Book','Match Winner',NULL,'home',?,?,'prematch')",
            (odd, captured.isoformat()),
        )
    report = odds_movement.clv_for_selection(conn, "m1", "home", 2.10, now=now)
    assert report["status"] == "ok"
    assert report["clv"]["closing_odd"] == 2.00
    assert report["clv"]["clv_percent"] == pytest.approx(5.0)
    assert report["clv"]["beat_closing"] is True


def test_health_reports_open_score_conflicts_and_stale_odds():
    conn = _memory()
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    conn.execute("CREATE TABLE matchiq_match_conflicts (field_name TEXT, status TEXT)")
    conn.execute("INSERT INTO matchiq_match_conflicts VALUES ('home_score','open')")
    conn.execute("INSERT INTO matches VALUES ('past','L','A','B','2026-11-20T12:00:00Z',NULL,NULL,'x','x')")
    conn.execute(
        "INSERT INTO matchiq_odds_snapshots(match_id,bookmaker,market,selection,odd,captured_at) "
        "VALUES ('past','Book','Match Winner','home',2.0,'2026-11-20T10:00:00Z')"
    )
    conn.execute("INSERT INTO player_match_stats VALUES ('Premier League','p1')")
    report = health.audit(conn, now=now)
    assert report["status"] == "critical"
    assert report["counts"]["stale_odds_matches"] == 1
    assert report["counts"]["matches_past_without_score"] == 1
    assert any(a["code"] == "score_conflicts_open" for a in report["alerts"])


def test_decision_cache_returns_the_computed_payload_and_refreshes(monkeypatch):
    conn = _memory()
    calls = []

    def fake_compute(conn, *, limit, competition, now):
        calls.append((limit, competition))
        return {"decisions": [], "evaluated": 0, "skipped": 0, "skipped_examples": []}

    monkeypatch.setattr(decisions, "compute_upcoming", fake_compute)
    first = decisions.get_upcoming(conn, limit=3, ttl_seconds=60)
    second = decisions.get_upcoming(conn, limit=3, ttl_seconds=60)
    assert first["cache"]["hit"] is False
    assert second["cache"]["hit"] is True
    assert len(calls) == 1
    refreshed = decisions.get_upcoming(conn, limit=3, ttl_seconds=60, refresh=True)
    assert refreshed["cache"]["hit"] is False
    assert len(calls) == 2


def test_model_performance_marks_small_groups_as_not_reportable():
    conn = _memory()
    conn.executescript(
        """
        CREATE TABLE predictions (
          prediction_id TEXT PRIMARY KEY, model_name TEXT, model_version TEXT,
          market TEXT, probability_raw REAL, probability_calibrated REAL,
          is_backtest INTEGER
        );
        DROP TABLE prediction_outcomes;
        CREATE TABLE prediction_outcomes (prediction_id TEXT PRIMARY KEY, settled INTEGER);
        """
    )
    for index, (probability, settled) in enumerate(((0.7, 1), (0.4, 0))):
        conn.execute(
            "INSERT INTO predictions VALUES (?,?,?,?,?,NULL,1)",
            (f"p{index}", "collective", "v1", "home_win", probability),
        )
        conn.execute("INSERT INTO prediction_outcomes VALUES (?,?)", (f"p{index}", settled))
    report = model_performance.summarize(conn)
    item = report["groups"][0]
    assert item["brier"] == pytest.approx(0.125)
    assert item["accuracy"] == 1.0
    assert item["reportable"] is False