"""Non-régression de la consolidation 4.0 (audit du 29/11/2026).

Chaque test correspond à un défaut réellement mesuré pendant la campagne :
écart de réconciliation, conflits non remontés, clôture trop ancienne, clé de
cache incomplète, masse hors grille perdue, marchés prédits mais non réglables,
unités EV et plafond de Kelly.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.v2.goals_model import (
    grid_truncation,
    market_probabilities,
    score_grid,
    selection_settles,
)
from backend.app.v3.decision import devig_1x2, kelly_fraction
from backend.app.v4 import decisions, odds_movement, sensitivity
from scripts.matchiq_v4_reconcile import _conflicts_crosscheck, _gap_explanation


def _audit_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE matches (
          id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT,
          kickoff TEXT, home_score INTEGER, away_score INTEGER,
          data_source TEXT, updated_at TEXT
        );
        CREATE TABLE matchiq_fixture_resolution (
          match_id TEXT, category TEXT, status TEXT, source TEXT,
          external_id TEXT, confidence TEXT
        );
        CREATE TABLE matchiq_match_conflicts (
          id INTEGER PRIMARY KEY AUTOINCREMENT, entity_type TEXT, match_id TEXT,
          field_name TEXT, status TEXT, details_json TEXT, detected_at TEXT
        );
        """
    )
    return conn


def _cache_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE matches (
          id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT,
          kickoff TEXT, home_score INTEGER, away_score INTEGER,
          data_source TEXT, updated_at TEXT
        );
        CREATE TABLE historical_matches (
          id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT,
          kickoff TEXT, home_score INTEGER, away_score INTEGER,
          data_source TEXT, updated_at TEXT
        );
        CREATE TABLE matchiq_odds_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, bookmaker TEXT,
          market TEXT, line TEXT, selection TEXT, odd REAL, captured_at TEXT, kind TEXT
        );
        CREATE TABLE availability_events (
          event_id INTEGER PRIMARY KEY, observed_at TEXT
        );
        CREATE TABLE calibration_models (
          market TEXT, method TEXT, brier_raw REAL, brier_calibrated REAL,
          sample_eval INTEGER, parameters TEXT, created_at TEXT, status TEXT
        );
        """
    )
    return conn


# --- Réconciliation -------------------------------------------------------


def test_gap_1876_is_explained_by_the_other_scoreless_categories_only():
    conn = _audit_db()
    now = datetime(2026, 11, 29, 13, 0, tzinfo=timezone.utc)
    rows = [
        ("m1", "2026-11-20T12:00:00+00:00", None, None),
        ("m2", "2026-11-20T12:00:00+00:00", None, None),
        ("m3", "2026-11-21T12:00:00+00:00", None, None),
        ("m4", "2026-11-22T12:00:00+00:00", 1, 0),
    ]
    for match_id, kickoff, home, away in rows:
        conn.execute(
            "INSERT INTO matches(id, kickoff, home_score, away_score) VALUES (?,?,?,?)",
            (match_id, kickoff, home, away),
        )
    for match_id, category in [
        ("m1", "no_result_found"),
        ("m2", "duplicate_fixture"),
        ("m3", "no_result_found"),
    ]:
        conn.execute(
            "INSERT INTO matchiq_fixture_resolution(match_id, category, status) "
            "VALUES (?, ?, 'classified')",
            (match_id, category),
        )
    resolution = {"no_result_found": 2, "duplicate_fixture": 1}
    gap = _gap_explanation(conn, now, resolution)

    assert gap["past_matches_without_score"] == 3
    assert gap["scoreless_resolution_categories"] == {
        "no_result_found": 2,
        "duplicate_fixture": 1,
    }
    # L'écart n'est pas une erreur de comptage : c'est la somme des autres
    # catégories sans score.
    assert gap["difference_past_minus_no_result"] == 1
    assert gap["other_scoreless_categories"] == 1
    assert gap["unclassified_past_without_score"] == 0
    assert gap["fully_explained"] is True


def test_gap_reports_unclassified_matches_instead_of_forcing_the_total():
    conn = _audit_db()
    now = datetime(2026, 11, 29, 13, 0, tzinfo=timezone.utc)
    conn.execute(
        "INSERT INTO matches(id, kickoff, home_score, away_score) VALUES "
        "('m1', '2026-11-20T12:00:00+00:00', NULL, NULL)"
    )
    gap = _gap_explanation(conn, now, {"no_result_found": 0})
    assert gap["unclassified_past_without_score"] == 1
    assert gap["fully_explained"] is False


def test_conflict_crosscheck_flags_a_divergence_never_escalated():
    conn = _audit_db()
    conn.execute(
        "INSERT INTO matchiq_match_conflicts(match_id, field_name, status) "
        "VALUES ('api:1', 'home_score', 'open')"
    )
    raised = {
        "identity": ["brazil serie a", "2026-10-26", "flamengo", "atletico mineiro"],
        "ids": ["espn-1", "api:1"],
        "score_state": "conflicting",
        "scores": [[1, 1], [3, 2]],
    }
    unraised = {
        "identity": ["spain copa del rey", "2026-10-29", "mijas", "real jaen"],
        "ids": ["espn-2", "api:2"],
        "score_state": "conflicting",
        "scores": [[0, 0], [1, 2]],
    }
    report = _conflicts_crosscheck(conn, [raised, unraised])
    assert report["conflicting_duplicate_groups"] == 2
    assert report["conflicting_groups_with_conflict_row"] == 1
    assert report["same_objects"] is False
    assert report["contradictory_groups_without_conflict_row"][0]["ids"] == ["espn-2", "api:2"]


# --- CLV et clôture -------------------------------------------------------


def test_a_price_six_hours_before_kickoff_is_not_a_closing_price():
    conn = _audit_db()
    conn.execute(
        "CREATE TABLE matchiq_odds_snapshots ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, bookmaker TEXT, "
        "market TEXT, line TEXT, selection TEXT, odd REAL, captured_at TEXT, kind TEXT)"
    )
    now = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)
    kickoff = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    conn.execute(
        "INSERT INTO matches(id, kickoff, home_score, away_score) VALUES "
        "('m1', ?, 1, 0)",
        (kickoff.isoformat(),),
    )
    captured = kickoff - timedelta(hours=6, minutes=14)
    conn.execute(
        "INSERT INTO matchiq_odds_snapshots(match_id, bookmaker, market, selection, odd, captured_at) "
        "VALUES ('m1','Book','Match Winner','home',4.62,?)",
        (captured.isoformat(),),
    )
    movement = odds_movement.movement_for_match(conn, "m1", now=now)
    item = movement["movements"][0]
    assert item["closing_odd"] is None
    assert item["closing_quality"] == "too_far_from_kickoff"
    assert item["minutes_before_kickoff"] == pytest.approx(374.0)
    assert item["last_prekickoff_odd"] == 4.62
    assert movement["closing_available"] == 0

    report = odds_movement.clv_for_selection(conn, "m1", "home", 4.60, now=now)
    assert report["status"] == "closing_unavailable"
    assert report["clv"] is None
    assert report["observed_closing_candidates"][0]["closing_quality"] == "too_far_from_kickoff"


def test_a_price_near_kickoff_is_accepted_as_closing():
    conn = _audit_db()
    conn.execute(
        "CREATE TABLE matchiq_odds_snapshots ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, bookmaker TEXT, "
        "market TEXT, line TEXT, selection TEXT, odd REAL, captured_at TEXT, kind TEXT)"
    )
    kickoff = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    conn.execute(
        "INSERT INTO matches(id, kickoff, home_score, away_score) VALUES ('m1', ?, 1, 0)",
        (kickoff.isoformat(),),
    )
    conn.execute(
        "INSERT INTO matchiq_odds_snapshots(match_id, bookmaker, market, selection, odd, captured_at) "
        "VALUES ('m1','Book','Match Winner','home',2.00,?)",
        ((kickoff - timedelta(minutes=45)).isoformat(),),
    )
    movement = odds_movement.movement_for_match(
        conn, "m1", now=kickoff + timedelta(hours=2)
    )
    assert movement["movements"][0]["closing_quality"] == "confirmed"
    assert movement["closing_available"] == 1


def test_a_future_match_with_a_score_is_quarantined_and_stays_open():
    from scripts.matchiq_v4_quarantine_future_scores import quarantine

    conn = _audit_db()
    now = datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)
    conn.execute(
        "INSERT INTO matches(id, kickoff, home_score, away_score) VALUES "
        "('future','2026-11-29T20:00:00+00:00',2,3)"
    )
    dry = quarantine(conn, now, apply=False)
    assert dry["suspects"] == 1
    assert dry["inserted"] == 0
    applied = quarantine(conn, now, apply=True)
    assert applied["inserted"] == 1
    row = conn.execute(
        "SELECT entity_type, field_name, status, details_json FROM matchiq_match_conflicts"
    ).fetchone()
    assert row["entity_type"] == "fixture"
    assert row["field_name"] == "score"
    assert row["status"] == "open"
    assert "future_match_with_score" in row["details_json"]
    # Le score n'est jamais modifié.
    assert conn.execute("SELECT home_score FROM matches").fetchone()[0] == 2
    again = quarantine(conn, now, apply=True)
    assert again["inserted"] == 0
    assert again["already_quarantined"] == 1


def test_health_flags_a_future_match_carrying_a_score_as_critical():
    from backend.app.v4 import health

    conn = _audit_db()
    now = datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)
    conn.execute(
        "INSERT INTO matches(id, kickoff, home_score, away_score) VALUES "
        "('future','2026-11-29T20:00:00+00:00',1,2)"
    )
    report = health.audit(conn, now=now)
    assert report["counts"]["matches_future_with_score"] == 1
    assert report["counts"]["matches_future_with_score_sample"][0]["id"] == "future"
    assert any(item["code"] == "future_matches_with_score" for item in report["alerts"])
    assert report["status"] == "critical"


def test_market_labels_are_normalised_before_grouping_odds_series():
    conn = _audit_db()
    conn.execute(
        "CREATE TABLE matchiq_odds_snapshots ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT, bookmaker TEXT, "
        "market TEXT, line TEXT, selection TEXT, odd REAL, captured_at TEXT, kind TEXT)"
    )
    kickoff = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    conn.execute(
        "INSERT INTO matches(id, kickoff, home_score, away_score) VALUES ('m1', ?, 1, 0)",
        (kickoff.isoformat(),),
    )
    # Même bookmaker, même issue, libellés fournisseur différents.
    for captured, label, odd in [
        (kickoff - timedelta(hours=8), "1x2", 2.20),
        (kickoff - timedelta(minutes=30), "Match Winner", 2.00),
    ]:
        conn.execute(
            "INSERT INTO matchiq_odds_snapshots(match_id, bookmaker, market, selection, odd, captured_at) "
            "VALUES ('m1','Book',?,'home',?,?)",
            (label, odd, captured.isoformat()),
        )
    movement = odds_movement.movement_for_match(
        conn, "m1", market="Match Winner", now=kickoff + timedelta(hours=2)
    )
    assert len(movement["movements"]) == 1
    item = movement["movements"][0]
    assert item["market"] == "1x2"
    assert sorted(item["market_raw"]) == ["1x2", "Match Winner"]
    assert item["observations"] == 2
    assert item["closing_quality"] == "confirmed"
    assert item["closing_odd"] == 2.00

    clv = odds_movement.clv_for_selection(
        conn, "m1", "home", 2.10, now=kickoff + timedelta(hours=2)
    )
    assert clv["status"] == "ok"
    assert clv["clv"]["closing_odd"] == 2.00


# --- Cotes, EV, Kelly -----------------------------------------------------


def test_devig_removes_the_overround_and_sums_to_one():
    result = devig_1x2({"home": 2.10, "draw": 3.40, "away": 3.60})
    assert result is not None
    assert result["overround"] > 1.0
    assert sum(result["fair"].values()) == pytest.approx(1.0, abs=1e-9)
    assert devig_1x2({"home": 2.10, "draw": 3.40, "away": 1.0}) is None
    assert devig_1x2({"home": 2.10, "draw": 3.40}) is None


def test_expected_value_uses_a_probability_between_zero_and_one():
    assert sensitivity.ev_percent(0.266574, 4.69) == pytest.approx(25.0232, abs=1e-3)
    assert sensitivity.ev_percent(0.0, 4.69) == -100.0
    # Une probabilité passée en pourcentage (26.6574) produit un EV absurde :
    # la fonction ne doit jamais être appelée avec cette unité.
    assert sensitivity.ev_percent(26.6574, 4.69) > 100.0


def test_four_everton_scenarios_are_reproducible():
    scenarios = {
        "base": (0.266574, 4.69, 25.0232),
        "probability_drop": (0.236574, 4.69, 10.9532),
        "odd_drop": (0.266574, 4.54, 21.0246),
        "combined": (0.236574, 4.54, 7.4046),
    }
    for name, (probability, odd, expected) in scenarios.items():
        assert sensitivity.ev_percent(probability, odd) == pytest.approx(
            expected, abs=1e-3
        ), name
    legacy = sensitivity.explain_legacy_discrepancy(0.266574, 0.261043, 4.69)
    assert legacy["audited_probability_at_delta"] == pytest.approx(0.236574)
    assert legacy["legacy_probability_at_delta"] == pytest.approx(0.231043)
    assert legacy["audited_ev_percent"] == pytest.approx(7.4046, abs=1e-3)
    assert legacy["legacy_ev_percent"] == pytest.approx(4.8935, abs=1e-3)
    # 0,003 de probabilité × 4,54 = 1,362 point de pourcentage, arrondi ici à
    # deux décimales par la fonction : l'écart affiché est bien 2,51 points.
    assert legacy["audited_ev_percent"] - legacy["legacy_ev_percent"] == pytest.approx(
        2.5111, abs=1e-3
    )


def test_kelly_is_never_negative_and_caps_at_five_percent():
    assert kelly_fraction(0.50, 2.1) == pytest.approx(0.045455, abs=1e-6)
    assert kelly_fraction(0.60, 5.0) == 0.05  # Kelly brut 50 %, plafonné
    assert kelly_fraction(0.40, 2.0) == 0.0
    assert kelly_fraction(0.90, 1.0) == 0.0
    assert kelly_fraction(0.90, None) == 0.0


# --- Modèle de buts -------------------------------------------------------


def test_score_grid_is_normalised_and_tail_mass_is_measured():
    grid = score_grid(1.45, 1.10)
    assert sum(probability for _, _, probability in grid) == pytest.approx(1.0, abs=1e-9)
    truncation = grid_truncation(1.45, 1.10)
    assert 0.0 <= truncation["tail_mass_before_normalisation"] < 1e-9
    assert truncation["status"] == "complete"
    assert truncation["normalisation_factor"] >= 1.0
    # Un λ extrême agrandit la grille au lieu d'absorber la queue.
    extreme = grid_truncation(6.0, 6.0)
    assert extreme["status"] == "complete"
    assert extreme["max_goals"] > truncation["max_goals"]
    assert extreme["tail_mass_before_normalisation"] < 1e-9


def test_markets_are_mutually_consistent_and_thresholds_do_not_collide():
    probabilities, labels, grid = market_probabilities(1.55, 1.20, 0.0)
    assert probabilities["home_win"] + probabilities["draw"] + probabilities["away_win"] == pytest.approx(1.0)
    assert probabilities["btts_yes"] + probabilities["btts_no"] == pytest.approx(1.0)
    over = [probabilities[f"over_{line}"] for line in ("0_5", "1_5", "2_5", "3_5", "4_5")]
    assert over == sorted(over, reverse=True)
    for line in ("0_5", "1_5", "2_5", "3_5", "4_5"):
        assert probabilities[f"over_{line}"] + probabilities[f"under_{line}"] == pytest.approx(1.0)
    # Over 0,5 = 1 - P(0-0), pas la probabilité d'Over 2,5.
    p00 = next(p for h, a, p in grid if h == 0 and a == 0)
    assert probabilities["over_0_5"] == pytest.approx(1.0 - p00)
    assert labels["over_0_5"] != labels["over_2_5"]


def test_every_predicted_market_can_be_settled():
    probabilities, _, _ = market_probabilities(1.4, 1.1, 0.0)
    unsettled = [
        key for key in probabilities
        if selection_settles(key, key, 2, 1) is None
    ]
    assert unsettled == []


def test_settlement_rules_cover_low_and_high_lines():
    assert selection_settles("under_0_5", "under_0_5", 0, 0) is True
    assert selection_settles("under_0_5", "under_0_5", 1, 0) is False
    assert selection_settles("under_4_5", "under_4_5", 3, 1) is True
    assert selection_settles("over_4_5", "over_4_5", 3, 2) is True
    assert selection_settles("home_goals_over_1_5", "home_goals_over_1_5", 2, 0) is True
    assert selection_settles("away_goals_under_0_5", "away_goals_under_0_5", 1, 0) is True
    assert selection_settles("home_win_by_2", "home_win_by_2", 2, 0) is True
    assert selection_settles("home_win_by_2", "home_win_by_2", 3, 0) is False
    assert selection_settles("away_win_by_3_plus", "away_win_by_3_plus", 0, 3) is True
    assert selection_settles("home_clean_sheet", "home_clean_sheet", 1, 0) is True
    assert selection_settles("away_win_to_nil", "away_win_to_nil", 0, 1) is True
    assert selection_settles("marche_inconnu", "x", 1, 0) is None


# --- Cache ----------------------------------------------------------------


def test_cache_key_changes_when_odds_change_and_old_entry_is_dropped():
    conn = _cache_db()
    now = datetime(2026, 11, 29, 13, 0, tzinfo=timezone.utc)
    first = decisions.get_upcoming(conn, limit=1, now=now)
    assert first["cache"]["hit"] is False
    second = decisions.get_upcoming(conn, limit=1, now=now)
    assert second["cache"]["hit"] is True
    assert second["cache"]["fingerprint"] == first["cache"]["fingerprint"]
    assert second["cache"]["model_signature"] == decisions.MODEL_SIGNATURE

    conn.execute(
        "INSERT INTO matchiq_odds_snapshots(match_id, bookmaker, market, selection, odd, captured_at) "
        "VALUES ('m1','Book','Match Winner','home',2.0,?)",
        (now.isoformat(),),
    )
    third = decisions.get_upcoming(conn, limit=1, now=now)
    assert third["cache"]["hit"] is False
    assert third["cache"]["fingerprint"] != first["cache"]["fingerprint"]
    keys = [row[0] for row in conn.execute("SELECT cache_key FROM matchiq_decision_cache")]
    assert len(keys) == 1


def test_pre_match_route_exposes_probability_checks_and_grid_tail(tmp_path):
    from backend.tests.test_pre_match_prediction import make_app_with_fixture

    client = make_app_with_fixture(tmp_path)
    response = client.get("/api/predictions/pre-match/future-1")
    assert response.status_code == 200, response.text
    checks = response.json()["probability_checks"]
    assert checks["one_x_two_sum"] == pytest.approx(1.0, abs=1e-9)
    assert checks["btts_sum"] == pytest.approx(1.0, abs=1e-9)
    assert 0.0 <= checks["grid"]["tail_mass_before_normalisation"] < 0.01
    assert checks["grid"]["normalisation_factor"] >= 1.0


def test_cache_expires_and_refresh_forces_a_recompute():
    conn = _cache_db()
    now = datetime(2026, 11, 29, 13, 0, tzinfo=timezone.utc)
    decisions.get_upcoming(conn, limit=1, ttl_seconds=60, now=now)
    assert decisions.get_upcoming(conn, limit=1, ttl_seconds=60, now=now)["cache"]["hit"] is True
    later = now + timedelta(seconds=61)
    assert decisions.get_upcoming(conn, limit=1, ttl_seconds=60, now=later)["cache"]["hit"] is False
    forced = decisions.get_upcoming(conn, limit=1, ttl_seconds=60, refresh=True, now=later)
    assert forced["cache"]["hit"] is False


# --- Pagination et surveillance ------------------------------------------


def test_matches_pagination_is_optional_and_reports_total(tmp_path):
    from fastapi.testclient import TestClient

    from backend.app.main import create_app

    db = tmp_path / "matches.sqlite3"
    client = TestClient(create_app(db))
    with sqlite3.connect(db) as conn:
        for index in range(5):
            conn.execute(
                "INSERT INTO matches (id, competition, home_team, away_team, kickoff,"
                " data_source, updated_at) VALUES (?,?,?,?,?,?,?)",
                (f"m{index}", "Test League", f"Home {index}", f"Away {index}",
                 f"2026-12-0{index + 1}T12:00:00+00:00", "espn",
                 "2026-11-29T00:00:00+00:00"),
            )

    full = client.get("/api/matches").json()
    assert full["count"] == 5 and full["total"] == 5
    assert full["limit"] is None and full["offset"] == 0

    page = client.get("/api/matches", params={"limit": 2, "offset": 1}).json()
    assert page["total"] == 5
    assert page["count"] == 2
    assert [item["id"] for item in page["items"]] == ["m1", "m2"]

    assert client.get("/api/matches", params={"limit": 0}).status_code == 422


def test_automation_subprocess_without_status_is_never_reported_operational():
    from scripts.matchiq_v3_automation import _finalize_status

    assert _finalize_status({"returncode": 0})["status"] == "applied"
    assert _finalize_status({"returncode": 2})["status"] == "error"
    assert _finalize_status({"status": "dry_run", "returncode": 0})["status"] == "dry_run"


# --- Cache du scan de recommandations ------------------------------------


def test_recommendations_scan_is_cached_and_invalidated_by_new_inputs(tmp_path):
    from backend.tests.test_pre_match_prediction import make_app_with_fixture

    client = make_app_with_fixture(tmp_path)
    url = (
        "/api/recommendations/bets?days_ahead=14&limit=5&region=Global"
        "&include_non_senior=true"
    )
    first = client.get(url)
    assert first.status_code == 200, first.text
    assert first.json()["cache"]["hit"] is False
    assert first.json()["cache"]["ttl_seconds"] == 300

    second = client.get(url)
    assert second.json()["cache"]["hit"] is True
    assert second.json()["predictions_computed"] == first.json()["predictions_computed"]

    with sqlite3.connect(tmp_path / "prediction.sqlite3") as conn:
        conn.execute(
            "INSERT INTO matches (id, competition, home_team, away_team, kickoff,"
            " data_source, updated_at) VALUES (?,?,?,?,?,?,?)",
            ("future-2", "Europe · Bundesliga", "Team Alpha", "Team Gamma",
             "2026-12-02T15:00:00+00:00", "espn", "2026-11-29T23:00:00+00:00"),
        )

    third = client.get(url)
    assert third.json()["cache"]["hit"] is False
    assert third.json()["cache"]["fingerprint"] != first.json()["cache"]["fingerprint"]
