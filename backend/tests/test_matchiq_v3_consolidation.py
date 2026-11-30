from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from backend.app.v2.unified_context import MatchContext, _availability_snapshot, _finalize
from backend.app.v2.goals_model import MARKET_LABELS
from backend.app.v3.decision import collect_odds, market_decision, match_verdict


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE players (
          player_key TEXT PRIMARY KEY, display_name TEXT, canonical_team_id TEXT
        );
        CREATE TABLE team_aliases (
          alias_id INTEGER PRIMARY KEY AUTOINCREMENT, alias_key TEXT, raw_label TEXT,
          team_id TEXT, competition_id TEXT, evidence TEXT, confidence REAL, created_at TEXT
        );
        CREATE TABLE availability_events (
          event_id INTEGER PRIMARY KEY AUTOINCREMENT, player_key TEXT NOT NULL,
          team_id TEXT NOT NULL, event_type TEXT NOT NULL, status TEXT NOT NULL,
          expected_return TEXT, start_date TEXT NOT NULL, end_date TEXT,
          source TEXT NOT NULL, reliability REAL, observed_at TEXT NOT NULL
        );
        CREATE TABLE matchiq_odds_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT, fixture_id TEXT, match_id TEXT,
          bookmaker TEXT, market TEXT, line TEXT, selection TEXT, odd REAL,
          published_at TEXT, captured_at TEXT, kind TEXT, source TEXT, raw_json TEXT
        );
        CREATE TABLE matchiq_manual_odds (
          id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, bookmaker TEXT, market TEXT,
          selection TEXT, decimal_odd REAL, captured_at TEXT, source TEXT
        );
        CREATE TABLE match_analysis_context (
          fixture_key TEXT PRIMARY KEY, match_id TEXT, competition TEXT, as_of TEXT,
          mode TEXT, inputs_hash TEXT, home_lambda REAL, away_lambda REAL,
          payload TEXT, coverage_json TEXT, model_version TEXT, created_at TEXT
        );
        """
    )
    return conn


@pytest.mark.parametrize(
    "market,probability,odd,fair",
    [
        ("home_win", 0.266574, 4.69, 0.206402),
        ("draw", 0.261222, 4.36, 0.226193),
        ("away_win", 0.472205, 1.80, 0.542645),
        ("double_chance_1x", 0.52, 1.55, 0.50),
        ("over_1_5", 0.78, 1.20, 0.76),
        ("over_2_5", 0.55, 1.75, 0.53),
        ("btts_yes", 0.56, 1.80, 0.54),
    ],
)
def test_market_math_keeps_gross_and_devigged_edges_separate(market, probability, odd, fair):
    entry = market_decision(
        market, probability, odd=odd, fair_probability=fair, calibrated=True,
        book_margin=0.033,
    )
    assert entry["implied_probability_gross"] == pytest.approx(1.0 / odd, abs=1e-6)
    assert entry["edge_gross_percent"] == pytest.approx((probability - 1.0 / odd) * 100, abs=1e-3)
    assert entry["edge_fair_percent"] == pytest.approx((probability - fair) * 100, abs=1e-3)
    assert entry["edge_percent"] == entry["edge_fair_percent"]
    assert entry["expected_value_per_unit"] == pytest.approx(probability * odd - 1.0, abs=1e-6)
    assert entry["bookmaker_margin"] == 0.033


def test_positive_ev_without_devigged_probability_is_never_a_value():
    entry = market_decision("home_win", 0.60, odd=3.0, fair_probability=None, calibrated=True)
    assert entry["decision"] == "no_value"
    assert "probabilite_sans_marge_absente" in entry["reasons"]
    assert entry["stake_suggested_percent"] is None


def test_every_supported_market_uses_the_same_numeric_contract():
    for market in MARKET_LABELS:
        entry = market_decision(market, 0.42, odd=2.5, fair_probability=0.39, calibrated=True)
        assert entry["implied_probability_gross"] == pytest.approx(0.4, abs=1e-9)
        assert entry["edge_gross_percent"] == pytest.approx(2.0, abs=1e-9)
        assert entry["edge_fair_percent"] == pytest.approx(3.0, abs=1e-9)
        assert entry["expected_value_per_unit"] == pytest.approx(0.05, abs=1e-9)


def test_stale_odds_are_never_a_value_and_have_a_stale_verdict():
    entry = market_decision(
        "home_win", 0.60, odd=3.0, fair_probability=0.30,
        calibrated=True, odds_fresh=False,
    )
    assert entry["decision"] == "no_value"
    assert "cote_perimee" in entry["reasons"]
    verdict = match_verdict(
        [entry], {"fresh": False, "status": "stale"}, model_mode="individual_collective",
    )
    assert verdict["verdict"] == "stale_odds"
    assert "cotes_stale" in verdict["reasons"]


def test_snapshots_pair_each_price_with_its_own_bookmaker_margin():
    conn = _conn()
    captured = datetime.now(timezone.utc).isoformat()
    books = {
        "Pinnacle": {"home": 4.69, "draw": 4.08, "away": 1.74},
        "1xBet": {"home": 4.62, "draw": 4.36, "away": 1.76},
        "Betano": {"home": 4.40, "draw": 4.15, "away": 1.80},
    }
    for book, sides in books.items():
        for side, odd in sides.items():
            conn.execute(
                "INSERT INTO matchiq_odds_snapshots(match_id, bookmaker, market, selection, odd, captured_at) "
                "VALUES (?,?,?,?,?,?)",
                ("m1", book, "Match Winner", side, odd, captured),
            )
    info = collect_odds(conn, {"id": "m1"})
    assert info["status"] == "fresh"
    assert info["source"] == "API-Football (snapshots)"
    assert info["bookmakers"] == {"home": "Pinnacle", "draw": "1xBet", "away": "Betano"}
    assert info["fair_by_side"]["home"] == pytest.approx(0.206402, abs=1e-6)
    assert info["fair_by_side"]["away"] == pytest.approx(0.542645, abs=1e-6)
    assert info["mixed_bookmakers"] is True
    assert info["devig"] is None


def test_fresh_manual_winamax_entry_wins_over_api_snapshot():
    conn = _conn()
    captured = datetime.now(timezone.utc).isoformat()
    conn.executemany(
        "INSERT INTO matchiq_manual_odds(match_id, bookmaker, market, selection, decimal_odd, captured_at, source) "
        "VALUES (?,?,?,?,?,?,?)",
        [("m1", "Winamax", "1x2", side, odd, captured, "manual")
         for side, odd in (("home", 4.5), ("draw", 4.1), ("away", 1.85))],
    )
    conn.executemany(
        "INSERT INTO matchiq_odds_snapshots(match_id, bookmaker, market, selection, odd, captured_at) "
        "VALUES (?,?,?,?,?,?)",
        [("m1", "Pinnacle", "Match Winner", side, odd, captured)
         for side, odd in (("home", 4.69), ("draw", 4.08), ("away", 1.74))],
    )
    info = collect_odds(conn, {"id": "m1"})
    assert info["source"] == "saisie manuelle"
    assert info["odds"] == {"home": 4.5, "draw": 4.1, "away": 1.85}


def test_availability_cutoff_and_validity_are_strict():
    conn = _conn()
    conn.execute(
        "INSERT INTO players(player_key, display_name, canonical_team_id) VALUES ('p1','Player','lg:a')"
    )
    conn.executemany(
        "INSERT INTO availability_events(player_key, team_id, event_type, status, start_date, "
        "end_date, source, reliability, observed_at) VALUES (?,?,?,?,?,?,?,?,?)",
        [
            ("p1", "lg:a", "injury", "out", "2024-03-01", None, "test", 1.0, "2024-06-01T00:00:00+00:00"),
            ("p2", "lg:a", "injury", "out", "2024-03-01", None, "test", 1.0, "2024-12-15T00:00:00+00:00"),
            ("p3", "lg:a", "injury", "out", "2024-01-01", "2024-01-31", "test", 1.0, "2024-02-01T00:00:00+00:00"),
        ],
    )
    before = _availability_snapshot(conn, "lg:a", "lg:b", "2024-12-01T00:00:00+00:00")
    assert [item["player_key"] for item in before["events"]] == ["p1"]
    after = _availability_snapshot(conn, "lg:a", "lg:b", "2024-12-31T00:00:00+00:00")
    assert {item["player_key"] for item in after["events"]} == {"p1", "p2"}


def test_availability_supplier_team_is_resolved_through_alias():
    conn = _conn()
    conn.execute("INSERT INTO players(player_key, display_name, canonical_team_id) VALUES ('p1','Player','lg:a')")
    conn.execute(
        "INSERT INTO team_aliases(alias_key, team_id) VALUES ('alpha','lg:a')"
    )
    conn.execute(
        "INSERT INTO availability_events(player_key, team_id, event_type, status, start_date, "
        "source, reliability, observed_at) VALUES ('p1','team:alpha','injury','out','2024-03-01',"
        "'test',1.0,'2024-06-01T00:00:00+00:00')"
    )
    snapshot = _availability_snapshot(conn, "lg:a", "lg:b", "2024-12-01T00:00:00+00:00")
    assert snapshot["home"] == 1
    assert snapshot["events"][0]["resolved_team_id"] == "lg:a"


def test_context_version_is_created_for_each_changed_input():
    conn = _conn()
    match = {"id": "m1", "competition": "LG", "home_team": "A", "away_team": "B",
             "kickoff": "2024-12-31T00:00:00+00:00"}
    ctx = MatchContext(
        match=match, as_of="2024-12-01T00:00:00+00:00", mode="insufficient_data",
        competition_id="lg", home_team_id="lg:a", away_team_id="lg:b", home=None, away=None,
        base_home=0.0, base_away=0.0, delta_attack_home=0.0, delta_attack_away=0.0,
        delta_defence_home=0.0, delta_defence_away=0.0, rho=0.0,
        coverage={"availability": 0},
        availability={"as_of": "2024-12-01T00:00:00+00:00", "events": []},
    )
    _finalize(conn, ctx, True)
    first = ctx.context_version
    ctx.as_of = "2024-12-02T00:00:00+00:00"
    _finalize(conn, ctx, True)
    assert ctx.context_version == first
    ctx.availability = {"as_of": ctx.as_of, "events": [{"player_key": "p1", "status": "out"}]}
    _finalize(conn, ctx, True)
    assert ctx.context_version != first
    assert conn.execute("SELECT COUNT(*) FROM match_analysis_context_versions").fetchone()[0] == 2
    assert conn.execute("SELECT MAX(version_id) FROM match_analysis_context_versions").fetchone()[0] == ctx.context_version
