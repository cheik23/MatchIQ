"""Preuves du gate scientifique MatchIQ 4.0 : disponibilité temporelle et grille.

Ces tests ne vérifient pas « qu'un filtre par date renvoie zéro ligne » : ils
vérifient le comportement aux bornes horaires réelles (disponibilité, fin de
rencontre, même jour) et l'exactitude de la distribution des scores.
"""
from __future__ import annotations

import sqlite3

import pytest

from backend.app.v2.goals_model import (
    GRID_TAIL_TOLERANCE,
    adaptive_grid,
    grid_truncation,
    market_probabilities,
)
from backend.app.v2.player_intelligence import _POSITION_DISTRIBUTION, build_profile
from backend.app.v2.team_intelligence import load_results
from backend.app.v3.competition_state import competition_state
from backend.app.v3.temporal import (
    filter_finished_history,
    is_available_and_valid,
    player_stat_availability,
)

DDL = """
CREATE TABLE historical_matches (
  id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT,
  kickoff TEXT, home_score INTEGER, away_score INTEGER, updated_at TEXT
);
CREATE TABLE matches (
  id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT,
  kickoff TEXT, home_score INTEGER, away_score INTEGER, updated_at TEXT
);
CREATE TABLE players (
  player_key TEXT PRIMARY KEY, display_name TEXT, position TEXT,
  position_group TEXT, canonical_team_id TEXT
);
CREATE TABLE player_match_stats (
  player_key TEXT, fixture_date TEXT, competition_name TEXT, team_name TEXT,
  stats_json TEXT, observed_at TEXT, captured_at TEXT, raw_json TEXT,
  fixture_key TEXT, reliability REAL
);
CREATE TABLE fixtures (
  fixture_id TEXT PRIMARY KEY, competition_id TEXT, home_team_id TEXT,
  away_team_id TEXT, kickoff_utc TEXT, home_score INTEGER, away_score INTEGER
);
CREATE TABLE availability_events (
  player_key TEXT, team_id TEXT, event_type TEXT, status TEXT,
  start_date TEXT, end_date TEXT, source TEXT, reliability REAL, observed_at TEXT
);
CREATE TABLE lineups (
  player_key TEXT, observed_at TEXT, status TEXT, is_starter INTEGER,
  team_id TEXT, fixture_external_id TEXT
);
"""


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(DDL)
    return conn


def _add_player(conn, key="p1", group="attacker"):
    conn.execute(
        "INSERT INTO players(player_key, display_name, position, position_group, "
        "canonical_team_id) VALUES (?,?,?,?,?)",
        (key, f"Joueur {key}", "FW", group, "team:a"),
    )


def _add_stat(conn, key, kickoff, observed, captured=None, minutes=90, goals=1):
    conn.execute(
        "INSERT INTO player_match_stats(player_key, fixture_date, competition_name, "
        "team_name, stats_json, observed_at, captured_at) VALUES (?,?,?,?,?,?,?)",
        (
            key,
            kickoff,
            "Ligue 1",
            "Paris SG",
            '{"minutes": %d, "goals": %d}' % (minutes, goals),
            observed,
            captured if captured is not None else observed,
        ),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# 1. Disponibilité temporelle
# ---------------------------------------------------------------------------
def test_information_observed_after_the_prediction_is_excluded():
    conn = _db()
    _add_player(conn)
    # Rencontre du 1er février, mais statistique collectée le 3 février :
    # elle n'existait pas au moment de la décision du 2 février.
    _add_stat(conn, "p1", "2024-02-01T20:00:00Z", "2024-02-03T09:00:00+00:00")
    profile = build_profile(conn, "p1", "2024-02-02T12:00:00+00:00")
    assert profile is not None
    assert profile.coverage["rows_seen"] == 0
    assert profile.coverage["temporal_audit"]["collected_after_decision"] == 1


def test_information_observed_before_the_prediction_is_usable_when_valid():
    conn = _db()
    _add_player(conn)
    _add_stat(conn, "p1", "2024-02-01T20:00:00Z", "2024-02-01T22:30:00+00:00")
    profile = build_profile(conn, "p1", "2024-02-02T12:00:00+00:00")
    assert profile.coverage["rows_seen"] == 1
    assert profile.season.minutes == 90


def test_earlier_match_of_the_same_day_is_usable_only_once_finished():
    conn = _db()
    _add_player(conn)
    # Coup d'envoi 12:00 UTC, fin physique au plus tôt 14:00.
    _add_stat(conn, "p1", "2024-02-02T12:00:00Z", "2024-02-02T13:00:00+00:00")

    before_end = build_profile(conn, "p1", "2024-02-02T13:30:00+00:00")
    assert before_end.coverage["rows_seen"] == 0
    assert before_end.coverage["temporal_audit"]["match_not_finished_at_decision"] == 1

    after_end = build_profile(conn, "p1", "2024-02-02T16:00:00+00:00")
    assert after_end.coverage["rows_seen"] == 1


def test_future_data_is_always_excluded():
    conn = _db()
    _add_player(conn)
    _add_stat(conn, "p1", "2024-03-05T20:00:00Z", "2024-03-05T23:00:00+00:00")
    profile = build_profile(conn, "p1", "2024-02-02T12:00:00+00:00")
    assert profile.coverage["rows_seen"] == 0
    assert profile.coverage["temporal_audit"]["match_in_future"] == 1


def test_unknown_availability_is_excluded_from_strict_computation():
    conn = _db()
    _add_player(conn)
    # Aucun horodatage de publication ni de collecte : impossible de prouver
    # la disponibilité, même si la rencontre est ancienne.
    _add_stat(conn, "p1", "2024-02-01T20:00:00Z", None, captured=None)
    conn.execute("UPDATE player_match_stats SET observed_at=NULL, captured_at=NULL")
    conn.commit()
    profile = build_profile(conn, "p1", "2024-02-02T12:00:00+00:00")
    assert profile.coverage["rows_seen"] == 0
    assert profile.coverage["temporal_audit"]["availability_unknown"] == 1


def test_provider_update_at_is_a_publication_proof_not_a_kickoff_guess():
    conn = _db()
    _add_player(conn)
    conn.execute(
        "INSERT INTO player_match_stats(player_key, fixture_date, stats_json, observed_at, "
        "captured_at, raw_json) VALUES ('p1','2024-02-01T20:00:00Z',"
        "'{\"minutes\": 90, \"goals\": 1}', NULL, '2024-02-02T10:00:00+00:00', ?)",
        ('{"updateAt": "2024-02-01T23:10:00.000Z"}',),
    )
    conn.commit()
    profile = build_profile(conn, "p1", "2024-02-02T12:00:00+00:00")
    assert profile.coverage["rows_seen"] == 1
    # La collecte reste la borne réelle : la ligne n'est disponible qu'à 10:00.
    row = conn.execute("SELECT * FROM player_match_stats").fetchone()
    availability = player_stat_availability(row)
    assert availability["publication_proof"] == "provider_update_at"
    assert availability["publication_at"] == "2024-02-01T23:10:00+00:00"
    assert availability["available_at"] == "2024-02-02T10:00:00+00:00"


def test_collection_before_kickoff_does_not_make_a_stat_available():
    # Une ligne de calendrier collectée avant la rencontre n'a aucune
    # statistique : elle ne doit jamais servir de preuve de performance.
    conn = _db()
    _add_player(conn)
    _add_stat(conn, "p1", "2024-02-01T20:00:00Z", "2024-02-01T10:00:00+00:00", minutes=0, goals=0)
    profile = build_profile(conn, "p1", "2024-02-02T12:00:00+00:00")
    assert profile.season.matches == 0
    assert profile.availability in {"unknown", None} or isinstance(profile.availability, str)


def test_validity_rule_is_explicit_about_reasons():
    ok, reason = is_available_and_valid(
        kickoff="2024-02-01T20:00:00Z",
        available_at="2024-02-01T23:00:00Z",
        decision_at="2024-02-02T12:00:00Z",
    )
    assert ok and reason == "available_and_valid"
    ok, reason = is_available_and_valid(
        kickoff="2024-02-02T10:30:00Z",
        available_at="2024-02-02T11:00:00Z",
        decision_at="2024-02-02T12:00:00Z",
    )
    assert not ok and reason == "match_not_finished_at_decision"
    ok, reason = is_available_and_valid(
        kickoff="2024-02-02T20:00:00Z",
        available_at="2024-02-01T23:00:00Z",
        decision_at="2024-02-02T12:00:00Z",
    )
    assert not ok and reason == "match_in_future"


# ---------------------------------------------------------------------------
# 2. Agrégats de saison et caches
# ---------------------------------------------------------------------------
def test_season_aggregates_never_include_a_future_match():
    conn = _db()
    rows = [
        ("m1", "Ligue 1", "Paris SG", "Lyon", "2024-02-01T20:00:00Z", 2, 1),
        ("m2", "Ligue 1", "Paris SG", "Lyon", "2024-02-02T19:00:00Z", 3, 0),
    ]
    for match_id, competition, home, away, kickoff, hs, aws in rows:
        conn.execute(
            "INSERT INTO historical_matches(id, competition, home_team, away_team, kickoff, "
            "home_score, away_score) VALUES (?,?,?,?,?,?,?)",
            (match_id, competition, home, away, kickoff, hs, aws),
        )
    conn.commit()
    # À 20:30 le 2 février, la rencontre du 2 février (19:00) n'est pas finie.
    state = competition_state(conn, now=_dt("2024-02-02T20:30:00Z"), min_results=0)
    entry = next(c for c in state["competitions"] if c["competition_family"])
    assert entry["results_total"] == 1
    assert entry["standings_top5"][0]["played"] == 1
    assert state["notes"]


def test_team_results_require_the_match_to_be_finished():
    conn = _db()
    for index, kickoff in enumerate(
        ("2024-01-01T12:00:00Z", "2024-01-02T12:00:00Z", "2024-01-03T12:00:00Z")
    ):
        conn.execute(
            "INSERT INTO fixtures(fixture_id, competition_id, home_team_id, away_team_id, "
            "kickoff_utc, home_score, away_score) VALUES (?,?,?,?,?,?,?)",
            (f"f{index}", "lg", "lg:a", "lg:b", kickoff, 1, 0),
        )
    conn.commit()
    # as_of = 13:00 le 2 janvier : le match de 12:00 est encore en jeu.
    results = load_results(conn, "lg", "2024-01-02T13:00:00+00:00")
    assert [r.kickoff.isoformat() for r in results] == ["2024-01-01T12:00:00+00:00"]
    results = load_results(conn, "lg", "2024-01-02T15:00:00+00:00")
    assert len(results) == 2


def test_position_distribution_cache_key_carries_the_full_instant():
    conn = _db()
    _POSITION_DISTRIBUTION.clear()
    for key in ("a1", "a2"):
        _add_player(conn, key)
    # Quatre rencontres de janvier, puis une le 2 février à 12:00 collectée à
    # 13:00 : le seuil de 450 minutes n'est atteint qu'à cette dernière.
    for day in range(28, 32):
        _add_stat(
            conn,
            "a1",
            f"2024-01-{day:02d}T12:00:00Z",
            f"2024-01-{day:02d}T15:00:00+00:00",
            goals=2,
        )
    _add_stat(conn, "a1", "2024-02-02T13:00:00Z", "2024-02-02T13:30:00+00:00", goals=2)
    for day in range(28, 31):
        _add_stat(
            conn,
            "a2",
            f"2024-01-{day:02d}T12:00:00Z",
            f"2024-01-{day:02d}T15:00:00+00:00",
            goals=1,
        )
    from backend.app.v2.player_intelligence import _position_distribution

    early = _position_distribution(conn, "attacker", "2024-02-02T14:00:00+00:00")
    late = _position_distribution(conn, "attacker", "2024-02-02T20:00:00+00:00")
    assert early == []
    assert len(late) == 1
    # Deux instants du même jour : deux entrées de cache distinctes.
    assert len(_POSITION_DISTRIBUTION) == 2


def test_history_filter_rejects_in_play_rows():
    rows = [
        {"kickoff": "2024-02-02T19:00:00Z"},
        {"kickoff": "2024-02-02T10:00:00Z"},
    ]
    kept = filter_finished_history(rows, "2024-02-02T13:00:00Z")
    assert [row["kickoff"] for row in kept] == ["2024-02-02T10:00:00Z"]


# ---------------------------------------------------------------------------
# 3. Grille adaptative
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "home_lambda,away_lambda",
    [(1.45, 1.05), (0.266574, 4.69), (3.0, 3.0), (6.0, 6.0), (0.02, 0.02)],
)
def test_one_x_two_sums_to_one_at_the_announced_precision(home_lambda, away_lambda):
    probabilities, _, grid = market_probabilities(home_lambda, away_lambda, 0.0)
    assert sum(p for _, _, p in grid) == pytest.approx(1.0, abs=1e-12)
    total = (
        probabilities["home_win"] + probabilities["draw"] + probabilities["away_win"]
    )
    assert total == pytest.approx(1.0, abs=1e-9)
    assert probabilities["btts_yes"] + probabilities["btts_no"] == pytest.approx(1.0, abs=1e-9)
    for line in ("0_5", "1_5", "2_5", "3_5", "4_5"):
        assert probabilities[f"over_{line}"] + probabilities[f"under_{line}"] == pytest.approx(
            1.0, abs=1e-9
        )


def test_grid_grows_with_lambdas_and_tail_is_controlled():
    small = grid_truncation(1.2, 1.0)
    large = grid_truncation(0.266574, 4.69)
    assert large["max_goals"] > small["max_goals"]
    assert small["tail_mass_before_normalisation"] <= GRID_TAIL_TOLERANCE
    assert large["tail_mass_before_normalisation"] <= GRID_TAIL_TOLERANCE
    assert small["status"] == large["status"] == "complete"


def test_capped_grid_is_declared_conditional_never_complete():
    grid, diagnostics = adaptive_grid(6.0, 6.0, cap=10, tolerance=GRID_TAIL_TOLERANCE)
    assert len(grid) == 121
    assert diagnostics["status"] == "truncated_at_cap"
    assert diagnostics["tail_mass_before_normalisation"] > GRID_TAIL_TOLERANCE
    # La grille brute n'est pas renormalisée : sa somme est exactement la masse
    # couverte annoncée, la queue restant explicitement hors grille.
    assert sum(p for _, _, p in grid) == pytest.approx(
        diagnostics["covered_mass_before_normalisation"], abs=1e-12
    )


def _dt(value):
    from backend.app.v3.temporal import parse_ts

    return parse_ts(value)
