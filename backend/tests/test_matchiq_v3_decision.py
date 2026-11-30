"""Tests MatchIQ 3.0 : décision, cotes, calibration, état des compétitions.

Aucun réseau, aucune base réelle : chaque test construit la base minimale dont
il a besoin, avec des valeurs explicites.
"""
from __future__ import annotations

import math
import random
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.v3.competition_state import competition_state, season_label
from backend.app.v3.decision import (
    KELLY_CAP,
    MIN_EDGE_PERCENT,
    build_decision,
    collect_odds,
    devig_1x2,
    kelly_fraction,
    market_decision,
    match_verdict,
)
from backend.app.v3.learning import (
    apply as apply_calibration,
    calibrate_market,
    fit_platt,
    load_samples,
    validated_models,
)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE matchiq_manual_odds (
            id INTEGER PRIMARY KEY, match_id TEXT, match_title TEXT, competition TEXT,
            home_team TEXT, away_team TEXT, kickoff TEXT, bookmaker TEXT, market TEXT,
            selection TEXT, line REAL, decimal_odd REAL, captured_at TEXT, note TEXT, source TEXT
        );
        CREATE TABLE matchiq_odds_cache (
            fixture_id TEXT, match_id TEXT, odds_json TEXT, captured_at TEXT,
            raw_events INTEGER, status TEXT
        );
        CREATE TABLE predictions (
            prediction_id TEXT, fixture_key TEXT, match_id TEXT, competition TEXT,
            home_team TEXT, away_team TEXT, kickoff TEXT, market TEXT, selection TEXT,
            label TEXT, probability_raw REAL, probability_calibrated REAL,
            probability_low REAL, probability_high REAL, fair_odds REAL,
            model_name TEXT, model_version TEXT, mode TEXT, data_coverage REAL,
            inputs_cutoff TEXT, created_at TEXT, is_backtest INTEGER
        );
        CREATE TABLE prediction_outcomes (
            prediction_id TEXT, fixture_key TEXT, home_score INTEGER, away_score INTEGER,
            settled INTEGER, brier REAL, log_loss REAL, settled_at TEXT
        );
        CREATE TABLE calibration_models (
            calibration_id TEXT, market TEXT, competition_family TEXT, method TEXT,
            train_end TEXT, eval_start TEXT, eval_end TEXT, sample_train INTEGER,
            sample_eval INTEGER, brier_raw REAL, brier_calibrated REAL,
            logloss_raw REAL, logloss_calibrated REAL, ece_raw REAL, ece_calibrated REAL,
            parameters TEXT, status TEXT, created_at TEXT
        );
        CREATE TABLE historical_matches (
            id TEXT, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT,
            home_score INTEGER, away_score INTEGER, data_source TEXT, updated_at TEXT
        );
        CREATE TABLE matches (
            id TEXT, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT,
            home_score INTEGER, away_score INTEGER, data_source TEXT, updated_at TEXT
        );
        """
    )
    return conn


def test_build_decision_applies_validated_platt_calibration_and_exposes_raw_probability():
    conn = _conn()
    raw_probability = 0.80
    calibration_model = {
        "method": "platt",
        "parameters": {"a": 0.5, "b": -0.1},
        "value_eligible": True,
    }
    calibration = {
        "status": "ok",
        "validated_markets": ["home_win"],
        "value_eligible_markets": ["home_win"],
        "models": {"home_win": calibration_model},
    }
    prediction = {
        "market_probabilities": {"home_win": raw_probability},
        "market_labels": {},
        "model": {"version": "test-v1"},
        "unified_context": {"mode": "full", "availability": {}},
    }
    match = {
        "id": "test-match",
        "competition": "England Premier League",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "kickoff": "2026-12-01T19:00:00+00:00",
    }

    result = build_decision(conn, match, prediction, calibration=calibration)
    item = next(row for row in result["markets"] if row["market"] == "home_win")
    expected = apply_calibration(raw_probability, calibration_model)

    assert item["model_probability_raw"] == pytest.approx(raw_probability)
    assert item["model_probability_calibrated"] == pytest.approx(expected)
    assert item["model_probability"] == pytest.approx(expected)
    assert item["calibration_method"] == "platt"
    assert item["calibration_applied"] is True
    assert result["calibration"]["applied_markets"] == ["home_win"]


def test_build_decision_fails_closed_when_calibration_parameters_are_missing():
    conn = _conn()
    raw_probability = 0.62
    calibration = {
        "status": "ok",
        "validated_markets": ["home_win"],
        "value_eligible_markets": ["home_win"],
        "models": {},
    }
    prediction = {
        "market_probabilities": {"home_win": raw_probability},
        "market_labels": {},
        "model": {"version": "test-v1"},
        "unified_context": {"mode": "full", "availability": {}},
    }
    match = {
        "id": "test-match",
        "competition": "England Premier League",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "kickoff": "2026-12-01T19:00:00+00:00",
    }

    result = build_decision(conn, match, prediction, calibration=calibration)
    item = next(row for row in result["markets"] if row["market"] == "home_win")

    assert item["model_probability"] == pytest.approx(raw_probability)
    assert item["model_probability_calibrated"] is None
    assert item["calibration_applied"] is False
    assert result["calibration"]["validated_markets"] == []
    assert result["calibration"]["value_eligible_markets"] == []


# --------------------------------------------------------------------------
# Cotes et marge
# --------------------------------------------------------------------------


def test_devig_removes_the_margin():
    result = devig_1x2({"home": 2.0, "draw": 3.5, "away": 4.0})
    assert result is not None
    assert abs(sum(result["fair"].values()) - 1.0) < 1e-9
    assert result["overround"] > 1.0
    assert result["fair"]["home"] > result["fair"]["away"]
    assert result["method"] == "proportionnel"


def test_devig_rejects_incomplete_or_invalid_books():
    assert devig_1x2({"home": 2.0, "draw": 3.5}) is None
    assert devig_1x2({"home": 1.0, "draw": 3.5, "away": 4.0}) is None


def test_kelly_is_never_negative_and_capped():
    # p=0,55 à la cote 2,00 : Kelly brut = 10 % de bankroll, plafonné à 5 %.
    assert kelly_fraction(0.55, 2.0) == pytest.approx(KELLY_CAP)
    assert kelly_fraction(0.40, 2.0) == 0.0  # EV négative : aucune mise
    assert kelly_fraction(0.95, 10.0) <= KELLY_CAP
    assert kelly_fraction(0.30, 4.0) == pytest.approx(0.05)


# --------------------------------------------------------------------------
# Décisions par marché
# --------------------------------------------------------------------------


def test_missing_odds_never_produce_a_value_decision():
    entry = market_decision("over_2_5", 0.62, odd=None)
    assert entry["decision"] == "no_odds"
    assert "cote_absente" in entry["reasons"]
    assert entry["stake_suggested_percent"] is None


def test_insufficient_data_is_an_abstention():
    entry = market_decision(
        "home_win", 0.55, odd=2.4, fair_probability=0.42, model_mode="insufficient_data",
        calibrated=True,
    )
    assert entry["decision"] == "avoid"
    assert "donnees_insuffisantes" in entry["reasons"]


def test_low_probability_market_is_flagged_as_avoid():
    entry = market_decision("away_win", 0.02, odd=60.0, fair_probability=0.015)
    assert entry["decision"] == "avoid"
    assert "probabilite_trop_faible" in entry["reasons"]


def test_negative_expected_value_is_no_value():
    # p=0.50, cote 1.80 : EV = -10 %
    entry = market_decision("home_win", 0.50, odd=1.80, fair_probability=0.50)
    assert entry["decision"] == "no_value"
    assert entry["expected_value_per_unit"] == pytest.approx(-0.10)
    assert "esperance_insuffisante" in entry["reasons"]


def test_positive_edge_without_calibration_is_unconfirmed():
    # p=0.52, cote 2.10 : EV = +9,2 %
    entry = market_decision("home_win", 0.52, odd=2.10, fair_probability=0.46, calibrated=False)
    assert entry["decision"] == "value_unconfirmed"
    assert entry["stake_suggested_percent"] is None
    assert "calibration_non_validee" in entry["reasons"]


def test_positive_edge_with_identity_calibration_only_is_unconfirmed():
    # `identity` est calibré mais n'améliore ni Brier ni log loss : aucune
    # value ne doit être publiée sur cette seule base.
    entry = market_decision(
        "home_win", 0.52, odd=2.10, fair_probability=0.46,
        calibrated=True, value_eligible=False,
    )
    assert entry["decision"] == "value_unconfirmed"
    assert "calibration_sans_gain_hors_echantillon" in entry["reasons"]
    assert entry["stake_suggested_percent"] is None


def test_positive_edge_with_calibration_becomes_a_candidate():
    entry = market_decision("home_win", 0.52, odd=2.10, fair_probability=0.46, calibrated=True)
    assert entry["decision"] == "value_candidate"
    assert entry["stake_suggested_percent"] > 0
    assert entry["stake_suggested_percent"] <= KELLY_CAP * 100
    assert entry["edge_percent"] == pytest.approx(6.0, abs=1e-6)
    assert entry["expected_value_per_unit"] * 100 > MIN_EDGE_PERCENT


def test_verdict_prefers_value_then_watch_then_no_bet():
    odds_meta = {"fresh": True, "status": "fresh"}
    value = market_decision("home_win", 0.52, odd=2.10, fair_probability=0.46, calibrated=True)
    unconfirmed = market_decision("home_win", 0.52, odd=2.10, fair_probability=0.46)
    nothing = market_decision("home_win", 0.50, odd=1.80, fair_probability=0.50)
    assert match_verdict([value], odds_meta)["verdict"] == "value_candidate"
    assert match_verdict([unconfirmed], odds_meta)["verdict"] == "watch"
    assert match_verdict([nothing], odds_meta)["verdict"] == "no_bet"


def test_verdict_distinguishes_missing_odds_from_a_bad_match():
    no_odds_market = market_decision("home_win", 0.5, odd=None)
    # Un marché écarté pour probabilité trop faible ne doit pas transformer un
    # match sans cote en « rencontre à éviter ».
    tiny = market_decision("home_win_by_3_plus", 0.02, odd=None)
    missing = {"fresh": False, "status": "missing"}
    verdict = match_verdict([no_odds_market, tiny], missing)
    assert verdict["verdict"] == "no_odds"
    assert "aucune_cote_pour_aucun_marche" in verdict["reasons"]

    abstention = match_verdict(
        [market_decision("home_win", 0.5, odd=2.0, model_mode="insufficient_data")],
        {"fresh": True, "status": "fresh"},
        model_mode="insufficient_data",
    )
    assert abstention["verdict"] == "avoid"
    assert "donnees_insuffisantes" in abstention["reasons"]


# --------------------------------------------------------------------------
# Lecture des cotes réelles
# --------------------------------------------------------------------------


def test_manual_odds_are_read_with_freshness_and_devig():
    conn = _conn()
    captured = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    for side, odd in (("home", 2.05), ("draw", 3.40), ("away", 3.80)):
        conn.execute(
            "INSERT INTO matchiq_manual_odds (match_id, bookmaker, market, selection,"
            " decimal_odd, captured_at, source) VALUES (?,?,?,?,?,?,?)",
            ("m1", "Winamax", "1x2", side, odd, captured, "manual"),
        )
    info = collect_odds(conn, {"id": "m1"})
    assert info["status"] == "fresh"
    assert info["odds"] == {"home": 2.05, "draw": 3.40, "away": 3.80}
    assert info["bookmakers"]["home"] == "Winamax"
    assert info["devig"]["fair"]["home"] > 0.4


def test_stale_and_incomplete_odds_are_never_called_fresh():
    conn = _conn()
    old = (datetime.now(timezone.utc) - timedelta(hours=200)).isoformat()
    for side, odd in (("home", 2.0), ("draw", 3.4), ("away", 3.9)):
        conn.execute(
            "INSERT INTO matchiq_manual_odds (match_id, market, selection, decimal_odd,"
            " captured_at) VALUES (?,?,?,?,?)",
            ("m2", "1x2", side, odd, old),
        )
    info = collect_odds(conn, {"id": "m2"})
    assert info["status"] == "stale"
    assert info["fresh"] is False

    conn2 = _conn()
    fresh = datetime.now(timezone.utc).isoformat()
    conn2.execute(
        "INSERT INTO matchiq_manual_odds (match_id, market, selection, decimal_odd, captured_at)"
        " VALUES (?,?,?,?,?)",
        ("m3", "1x2", "home", 2.0, fresh),
    )
    info2 = collect_odds(conn2, {"id": "m3"})
    assert info2["status"] == "incomplete"
    assert info2["devig"] is None


def test_snapshot_odds_never_mix_two_capture_times():
    conn = _conn()
    conn.execute(
        "CREATE TABLE matchiq_odds_snapshots (match_id TEXT, bookmaker TEXT, market TEXT,"
        " selection TEXT, odd REAL, captured_at TEXT)"
    )
    old = "2026-11-29T07:00:00+00:00"
    new = "2026-11-29T09:00:00+00:00"
    # Le book A est complet à 07:00 ; à 09:00 il n'a que domicile/extérieur.
    for side, odd in (("home", 2.0), ("draw", 3.4), ("away", 3.9)):
        conn.execute(
            "INSERT INTO matchiq_odds_snapshots VALUES (?,?,?,?,?,?)",
            ("m4", "A", "1x2", side, odd, old),
        )
    for side, odd in (("home", 2.1), ("away", 4.1)):
        conn.execute(
            "INSERT INTO matchiq_odds_snapshots VALUES (?,?,?,?,?,?)",
            ("m4", "A", "1x2", side, odd, new),
        )
    info = collect_odds(conn, {"id": "m4"})
    # La seule capture complète est celle de 07:00 : pas de mélange 07:00/09:00.
    assert info["captured_at"] == old
    assert info["odds"] == {"home": 2.0, "draw": 3.4, "away": 3.9}
    assert info["same_capture_time"] is True


def test_cache_odds_are_ignored_when_status_is_not_ok():
    conn = _conn()
    conn.execute(
        "INSERT INTO matchiq_odds_cache (fixture_id, match_id, odds_json, captured_at, status)"
        " VALUES (?,?,?,?,?)",
        ("123", "api-football:123", '{"home":{"odd":2.0}}',
         datetime.now(timezone.utc).isoformat(), "error"),
    )
    assert collect_odds(conn, {"id": "api-football:123"})["status"] == "missing"


# --------------------------------------------------------------------------
# Calibration
# --------------------------------------------------------------------------


def _insert_prediction(conn, *, pid, market, probability, settled, kickoff, backtest=0):
    conn.execute(
        "INSERT INTO predictions (prediction_id, market, selection, probability_raw,"
        " kickoff, is_backtest) VALUES (?,?,?,?,?,?)",
        (pid, market, market, probability, kickoff, backtest),
    )
    conn.execute(
        "INSERT INTO prediction_outcomes (prediction_id, settled) VALUES (?,?)",
        (pid, settled),
    )


def test_calibration_needs_enough_settled_predictions():
    conn = _conn()
    result = calibrate_market(conn, "home_win")
    assert result["status"] == "insufficient_settled"
    assert result["written"] is False


def test_overconfident_model_is_calibrated_and_validated():
    conn = _conn()
    rng = random.Random(7)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    grid = [0.55, 0.65, 0.75, 0.85, 0.95]
    for index in range(900):
        # Le modèle est systématiquement deux fois trop confiant :
        # il annonce p alors que la fréquence réelle n'est que p/2.
        probability = grid[index % len(grid)]
        actual = 1 if rng.random() < probability / 2 else 0
        _insert_prediction(
            conn, pid=f"p{index}", market="home_win", probability=probability,
            settled=actual, kickoff=(start + timedelta(hours=index)).isoformat(),
        )
    result = calibrate_market(conn, "home_win")
    assert result["status"] == "validated", result
    assert result["brier_calibrated"] < result["brier_raw"]
    assert result["written"] is True
    models = validated_models(conn, source="mixed")
    assert models["validated_markets"] == ["home_win"]
    assert models["models"]["home_win"]["parameters"]["a"] < 1.0


def test_calibration_reuses_unchanged_sample_window_and_recomputes_corrected_data():
    conn = _conn()
    rng = random.Random(71)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    grid = [0.55, 0.65, 0.75, 0.85, 0.95]
    for index in range(900):
        probability = grid[index % len(grid)]
        actual = 1 if rng.random() < probability / 2 else 0
        _insert_prediction(
            conn, pid=f"idem-{index}", market="home_win", probability=probability,
            settled=actual, kickoff=(start + timedelta(hours=index)).isoformat(),
        )

    first = calibrate_market(conn, "home_win", is_backtest=0)
    assert first["written"] is True
    assert first["reused"] is False
    assert conn.execute("SELECT COUNT(*) FROM calibration_models").fetchone()[0] == 1

    second = calibrate_market(conn, "home_win", is_backtest=0)
    assert second["written"] is False
    assert second["reused"] is True
    assert second["parameters"]["sample_fingerprint"] == first["parameters"]["sample_fingerprint"]
    assert conn.execute("SELECT COUNT(*) FROM calibration_models").fetchone()[0] == 1

    conn.execute(
        "UPDATE prediction_outcomes SET settled=1-settled WHERE prediction_id=?",
        ("idem-899",),
    )
    conn.commit()
    third = calibrate_market(conn, "home_win", is_backtest=0)
    assert third["written"] is True
    assert third["reused"] is False
    assert third["parameters"]["sample_fingerprint"] != first["parameters"]["sample_fingerprint"]
    assert conn.execute("SELECT COUNT(*) FROM calibration_models").fetchone()[0] == 2

def test_already_calibrated_market_is_validated_without_transformation():
    conn = _conn()
    rng = random.Random(11)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(900):
        probability = rng.choice([0.25, 0.50, 0.75])
        actual = 1 if rng.random() < probability else 0
        _insert_prediction(
            conn, pid=f"q{index}", market="over_2_5", probability=probability,
            settled=actual, kickoff=(start + timedelta(hours=index)).isoformat(),
        )
    result = calibrate_market(conn, "over_2_5")
    # Le modèle est déjà calibré et informatif : validé, sans transformation.
    assert result["status"] == "validated", result
    assert result["method"] == "identity"
    assert result["parameters"]["a"] == 1.0
    assert result["informative"] is True
    assert result["written"] is True
    models = validated_models(conn, source="mixed")
    assert models["validated_markets"] == ["over_2_5"]
    assert models["value_eligible_markets"] == []


def test_uninformative_market_is_rejected():
    conn = _conn()
    rng = random.Random(21)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(900):
        # Probabilité constante de 50 % et résultat sans lien : le taux de base
        # (0,25 de Brier) est aussi bon que le modèle.
        actual = 1 if rng.random() < 0.5 else 0
        _insert_prediction(
            conn, pid=f"r{index}", market="draw", probability=0.5,
            settled=actual, kickoff=(start + timedelta(hours=index)).isoformat(),
        )
    result = calibrate_market(conn, "draw")
    assert result["status"] == "rejected", result
    assert result["informative"] is False
    assert result["written"] is True
    assert validated_models(conn)["validated_markets"] == []


def test_validated_models_isolates_live_calibration_from_backtest():
    conn = _conn()
    conn.execute(
        "INSERT INTO calibration_models "
        "(calibration_id, market, method, train_end, eval_start, eval_end, "
        "sample_train, sample_eval, brier_raw, brier_calibrated, logloss_raw, "
        "logloss_calibrated, ece_raw, ece_calibrated, parameters, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("live-model", "home_win", "platt", "2026-01-01", "2026-01-02",
         "2026-01-03", 400, 150, 0.25, 0.20, 0.70, 0.60, 0.08, 0.03,
         '{"a":0.8,"b":-0.1,"source":"live"}', "validated",
         "2026-01-04T00:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO calibration_models "
        "(calibration_id, market, method, train_end, eval_start, eval_end, "
        "sample_train, sample_eval, brier_raw, brier_calibrated, logloss_raw, "
        "logloss_calibrated, ece_raw, ece_calibrated, parameters, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("backtest-model", "home_win", "platt", "2026-01-01", "2026-01-02",
         "2026-01-03", 900, 300, 0.25, 0.10, 0.70, 0.40, 0.08, 0.02,
         '{"a":0.4,"b":-0.2,"source":"backtest"}', "validated",
         "2026-01-05T00:00:00+00:00"),
    )
    conn.commit()

    live = validated_models(conn)
    backtest = validated_models(conn, source="backtest")
    all_sources = validated_models(conn, source="all")

    assert live["models"]["home_win"]["parameters"]["source"] == "live"
    assert live["models"]["home_win"]["parameters"]["a"] == pytest.approx(0.8)
    assert backtest["models"]["home_win"]["parameters"]["source"] == "backtest"
    assert backtest["models"]["home_win"]["parameters"]["a"] == pytest.approx(0.4)
    assert all_sources["models"]["home_win"]["parameters"]["source"] == "backtest"


def test_fit_platt_recovers_identity_on_calibrated_data():
    rng = random.Random(3)
    samples = []
    for _ in range(2000):
        p = rng.random()
        samples.append({"probability": p, "settled": 1 if rng.random() < p else 0})
    a, b = fit_platt(samples)
    assert 0.7 < a < 1.3
    assert abs(b) < 0.6


def test_samples_are_filtered_by_mode():
    conn = _conn()
    _insert_prediction(conn, pid="live", market="draw", probability=0.3, settled=1,
                       kickoff="2026-02-01T12:00:00+00:00", backtest=0)
    _insert_prediction(conn, pid="back", market="draw", probability=0.3, settled=0,
                       kickoff="2026-02-02T12:00:00+00:00", backtest=1)
    assert len(load_samples(conn, "draw", is_backtest=0)) == 1
    assert len(load_samples(conn, "draw", is_backtest=1)) == 1
    assert len(load_samples(conn, "draw")) == 2


# --------------------------------------------------------------------------
# État des compétitions
# --------------------------------------------------------------------------


def test_backtest_predictions_are_settled_from_history():
    from backend.app.v2.journal import fixture_key, settle_backtest

    conn = _conn()
    kickoff = "2026-11-20T12:00:00+00:00"
    conn.execute(
        "INSERT INTO historical_matches (id, competition, home_team, away_team, kickoff,"
        " home_score, away_score) VALUES ('h1','England Premier League','Arsenal','Chelsea',?,?,?)",
        (kickoff, 2, 1),
    )
    key = fixture_key(
        {"competition": "England Premier League", "home_team": "Arsenal",
         "away_team": "Chelsea", "kickoff": kickoff}
    )
    conn.execute(
        "INSERT INTO predictions (prediction_id, fixture_key, market, selection,"
        " probability_raw, kickoff, is_backtest) VALUES ('b1',?,?,?,?,?,1)",
        (key, "home_win", "home_win", 0.6, kickoff),
    )
    stats = settle_backtest(conn)
    assert stats["settled"] == 1
    row = conn.execute(
        "SELECT settled, brier FROM prediction_outcomes WHERE prediction_id='b1'"
    ).fetchone()
    assert row["settled"] == 1
    assert row["brier"] == pytest.approx(0.16)
    # 0,6 annoncé pour un gain : Brier = (0,6 − 1)²
    assert settle_backtest(conn)["settled"] == 0  # idempotent


def test_season_label_handles_the_summer_boundary():
    assert season_label("2026-02-10T12:00:00+00:00") == "2025/26"
    assert season_label("2026-08-10T12:00:00+00:00") == "2026/27"


def test_competition_state_reports_real_counts_and_standings():
    conn = _conn()
    rows = [
        ("eng.1", "England Premier League", "Arsenal", "Chelsea", "2026-11-20T12:00:00+00:00", 2, 0),
        ("eng.2", "England Premier League", "Chelsea", "Liverpool", "2026-11-21T12:00:00+00:00", 1, 1),
        ("eng.3", "England Premier League", "Liverpool", "Arsenal", "2026-11-22T12:00:00+00:00", 0, 3),
        ("ita.1", "Italy Serie A", "Inter", "Milan", "2026-11-22T12:00:00+00:00", 1, 0),
    ]
    for row in rows:
        conn.execute(
            "INSERT INTO historical_matches (id, competition, home_team, away_team, kickoff,"
            " home_score, away_score) VALUES (?,?,?,?,?,?,?)",
            row,
        )
    state = competition_state(
        conn, now=datetime(2026, 11, 28, tzinfo=timezone.utc), min_results=0
    )
    families = {entry["competition_family"]: entry for entry in state["competitions"]}
    assert "england premier league" in families
    league = families["england premier league"]
    assert league["results_total"] == 3
    assert league["teams"] == 3
    assert league["season"] == "2026/27"
    assert league["home_win_rate"] == pytest.approx(1 / 3, abs=1e-4)
    assert league["draw_rate"] == pytest.approx(1 / 3, abs=1e-4)
    assert league["away_win_rate"] == pytest.approx(1 / 3, abs=1e-4)
    assert league["standings_top5"][0]["team"] == "Arsenal"
    assert league["standings_top5"][0]["points"] == 6
    assert league["avg_goals_per_match"] == pytest.approx(7 / 3, abs=1e-3)
    assert league["data_sufficient"] is False  # moins de 200 résultats
    assert families["england premier league"]["upcoming_matches"] == 0
