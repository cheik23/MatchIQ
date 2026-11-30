"""Tests du socle MatchIQ 2.0 (référentiels, moteurs, fusion, journal)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.v2.db import connect
from backend.app.v2.goals_model import (
    MARKET_LABELS, estimate_rho, market_probabilities, score_grid, selection_settles,
)
from backend.app.v2.journal import (
    fixture_key, journal_summary, record_predictions, settle_fixture,
)
from backend.app.v2.player_intelligence import (
    _POSITION_DISTRIBUTION,
    _position_distribution,
    build_profile,
    parse_stats,
)
from backend.app.v2.player_registry import position_group
from backend.app.v2.schema import backfill_registry, ensure_v2_schema
from backend.app.v2.team_intelligence import (
    Result, fit_elo, fit_league, form_effect, load_results,
)
from backend.app.v2.team_registry import (
    TeamRegistry, canonical_key, consolidate_family,
)
from backend.app.v2.unified_context import _capacity, build_context


BASE_DDL = """
CREATE TABLE IF NOT EXISTS historical_matches (
  id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT,
  home_score INTEGER, away_score INTEGER, data_source TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS matches (
  id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT,
  home_score INTEGER, away_score INTEGER, data_source TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS players (
  player_key TEXT PRIMARY KEY, display_name TEXT, position TEXT, position_group TEXT,
  canonical_team_id TEXT, created_at TEXT, updated_at TEXT, last_seen_at TEXT,
  entity_type TEXT DEFAULT 'player'
);
CREATE TABLE IF NOT EXISTS player_match_stats (
  player_key TEXT, fixture_date TEXT, competition_name TEXT, team_name TEXT,
  stats_json TEXT, observed_at TEXT, captured_at TEXT, raw_json TEXT
);
"""


def _db(tmp_path, name="v2.sqlite3"):
    conn = connect(tmp_path / name)
    conn.executescript(BASE_DDL)
    ensure_v2_schema(conn)
    return conn


# ---------------------------------------------------------------------------
# Référentiel équipes
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "left,right",
    [
        ("Bayer 04 Leverkusen", "Bayer Leverkusen"),
        ("Bologna", "Bologna FC 1909"),
        ("Udinese", "Udinese Calcio"),
    ],
)
def test_canonical_key_merges_documented_variants(left, right):
    assert canonical_key(left) == canonical_key(right)


def test_canonical_key_does_not_merge_distinct_clubs():
    assert canonical_key("Manchester City") != canonical_key("Manchester United")
    assert canonical_key("Deportivo") != canonical_key("Deportivo Alaves")
    assert canonical_key("Bristol City") != canonical_key("Bristol Rovers")


def test_consolidate_family_prefers_full_name_and_flags_ambiguity():
    mapping, ambiguous = consolidate_family({"leeds", "leeds united", "coventry", "coventry city"})
    assert mapping["leeds"] == "leeds united"
    assert mapping["coventry"] == "coventry city"
    assert ambiguous == []


def test_registry_resolution_is_competition_scoped(tmp_path):
    conn = _db(tmp_path, "reg.sqlite3")
    now = datetime.now(timezone.utc).isoformat()
    registry = TeamRegistry()
    registry.add_team(conn, "portugal-primeira-liga:nacional", "Nacional", now)
    registry.add_team(conn, "uruguay-primera-division:nacional", "Nacional", now)
    registry.add_alias(conn, "Nacional", "portugal-primeira-liga:nacional", now,
                       competition_id="portugal primeira liga")
    registry.add_alias(conn, "Nacional", "uruguay-primera-division:nacional", now,
                       competition_id="uruguay primera division")
    conn.commit()
    registry.load(conn)

    assert registry.resolve("Nacional", "portugal primeira liga").team_id == "portugal-primeira-liga:nacional"
    assert registry.resolve("Nacional", "uruguay primera division").team_id == "uruguay-primera-division:nacional"

    # Sans compétition, deux clubs partagent le nom canonique : refus explicite,
    # jamais de choix muet.
    unresolved = registry.resolve("Nacional")
    assert unresolved.team_id is None
    assert unresolved.method == "ambiguous_without_competition"


def test_registry_refuses_similarity_only_match(tmp_path):
    conn = _db(tmp_path, "reg2.sqlite3")
    now = datetime.now(timezone.utc).isoformat()
    registry = TeamRegistry()
    registry.add_team(conn, "france-ligue-1:lyon", "Lyon", now)
    registry.add_alias(conn, "Lyon", "france-ligue-1:lyon", now, competition_id="france ligue 1")
    conn.commit()
    registry.load(conn)
    # Lyon Duchère est un autre club : aucune fusion par simple inclusion.
    assert registry.resolve("Lyon Duchere AS", "france ligue 1").team_id is None


def test_backfill_preserves_history_and_creates_entities(tmp_path):
    conn = _db(tmp_path, "bf.sqlite3")
    rows = [
        ("h1", "Ligue 1", "Paris SG", "Lyon", "2024-08-10T19:00:00+00:00", 2, 1, "openfootball"),
        ("h2", "Ligue 1", "Paris Saint-Germain FC", "Olympique Lyonnais", "2024-09-10T19:00:00+00:00", 1, 1, "openfootball"),
        ("h3", "Ligue 1", "Lens", "Marseille", "2024-09-11T19:00:00+00:00", 0, 2, "openfootball"),
    ]
    conn.executemany(
        "INSERT INTO historical_matches VALUES (?,?,?,?,?,?,?,?,?)",
        [(*row, "2024-09-12") for row in rows],
    )
    conn.commit()
    report = backfill_registry(conn)
    after = conn.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0]
    assert after == 3
    teams = {r[0] for r in conn.execute("SELECT team_id FROM teams")}
    # Paris SG et Paris Saint-Germain FC deviennent une seule équipe.
    assert "france-ligue-1:paris-saint-germain" in teams
    assert report["fixtures_inserted"] >= 2


# ---------------------------------------------------------------------------
# Référentiel joueurs
# ---------------------------------------------------------------------------
def test_position_group_mapping_and_unknown():
    assert position_group("GK") == "goalkeeper"
    assert position_group("Defender") == "defender"
    assert position_group("") is None


def test_parse_stats_never_invents_missing_metrics():
    parsed = parse_stats('{"minutes": 90, "goals_scored": 1}')
    assert parsed["minutes"] == 90
    assert parsed["goals"] == 1
    assert parsed["xg"] is None
    assert parsed["tackles"] is None


def test_player_profile_excludes_zero_minutes_and_penalises_small_samples(tmp_path):
    conn = _db(tmp_path, "players.sqlite3")
    for key, position in (("p1", "FW"), ("p2", "FW")):
        conn.execute(
            "INSERT INTO players(player_key, display_name, position, position_group, created_at, "
            "updated_at, last_seen_at, entity_type) VALUES (?,?,?,?,?,?,?, 'player')",
            (key, f"Joueur {key}", position, "attacker", "2024-01-01", "2024-01-01", "2024-01-01"),
        )
    for day in range(1, 6):
        collected = f"2024-02-0{day + 1}T06:00:00+00:00"
        conn.execute(
            "INSERT INTO player_match_stats(player_key, fixture_date, competition_name, team_name, "
            "stats_json, observed_at, captured_at) VALUES ('p1', ?, 'Ligue 1', 'Paris SG', ?, ?, ?)",
            (f"2024-02-0{day}", '{"minutes": 90, "goals": 1}', collected, collected),
        )
        conn.execute(
            "INSERT INTO player_match_stats(player_key, fixture_date, competition_name, team_name, "
            "stats_json, observed_at, captured_at) VALUES ('p2', ?, 'Ligue 1', 'Paris SG', ?, ?, ?)",
            (f"2024-02-0{day}", '{"minutes": 0}', collected, collected),
        )
    conn.commit()

    profile = build_profile(conn, "p1", "2024-12-31T00:00:00+00:00")
    assert profile is not None
    assert profile.season.matches == 5
    assert profile.season.minutes == 450
    assert profile.per90["goals"] == pytest.approx(1.0)
    assert 0 < profile.reliability < 0.6

    empty = build_profile(conn, "p2", "2024-12-31T00:00:00+00:00")
    assert empty is not None
    assert empty.season.matches == 0
    assert empty.contribution is None
    assert empty.reliability <= 0.1


def test_player_profile_excludes_same_day_matches_after_the_cutoff(tmp_path):
    conn = _db(tmp_path, "cutoff.sqlite3")
    conn.execute(
        "INSERT INTO players(player_key, display_name, position, position_group, created_at, "
        "updated_at, last_seen_at, entity_type) VALUES ('p3','Joueur p3','FW','attacker',"
        "'2024-01-01','2024-01-01','2024-01-01','player')"
    )
    for kickoff, collected in (
        ("2024-02-01T20:00:00Z", "2024-02-02T00:30:00+00:00"),
        ("2024-02-02T20:00:00Z", "2024-02-03T00:30:00+00:00"),
    ):
        conn.execute(
            "INSERT INTO player_match_stats(player_key, fixture_date, competition_name, team_name, "
            "stats_json, observed_at, captured_at) VALUES ('p3', ?, 'Ligue 1', 'Paris SG', "
            "'{\"minutes\": 90, \"goals\": 1}', ?, ?)",
            (kickoff, collected, collected),
        )
    conn.commit()

    # À midi le 2 février, le match du 2 février au soir n'a pas encore eu lieu :
    # seule la journée du 1er février doit compter.
    profile = build_profile(conn, "p3", "2024-02-02T12:00:00+00:00")
    assert profile is not None
    assert profile.season.matches == 1
    assert profile.season.minutes == 90


def test_position_distribution_cache_is_keyed_by_day_not_month(tmp_path):
    conn = _db(tmp_path, "position_cache.sqlite3")
    for key in ("p4", "p5", "p6"):
        conn.execute(
            "INSERT INTO players(player_key, display_name, position, position_group, created_at, "
            "updated_at, last_seen_at, entity_type) VALUES (?,?,'FW','attacker',"
            "'2024-01-01','2024-01-01','2024-01-01','player')",
            (key, f"Joueur {key}"),
        )
    for index in range(6):
        day = f"2024-11-{10 + index:02d}"
        conn.execute(
            "INSERT INTO player_match_stats(player_key, fixture_date, stats_json, observed_at, captured_at)"
            " VALUES ('p6', ?, '{\"minutes\": 90, \"goals\": 2}', ?, ?)",
            (day, f"{day}T23:00:00+00:00", f"{day}T23:00:00+00:00"),
        )
    conn.commit()
    _POSITION_DISTRIBUTION.clear()

    early = _position_distribution(conn, "attacker", "2024-11-01T00:00:00+00:00")
    late = _position_distribution(conn, "attacker", "2024-11-30T00:00:00+00:00")
    # p6 n'a joué qu'en novembre : la distribution du 30 doit le contenir, celle
    # du 1er non. Une clé mensuelle renverrait la même liste pour les deux dates.
    assert early == []
    assert len(late) == 1
    assert len(_POSITION_DISTRIBUTION) == 2


# ---------------------------------------------------------------------------
# Intelligence collective
# ---------------------------------------------------------------------------
def _synthetic_results(n: int = 60) -> list[Result]:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    results = []
    for i in range(n):
        home = "A" if i % 2 == 0 else "B"
        away = "B" if home == "A" else "A"
        results.append(
            Result(home_id=home, away_id=away,
                   home_goals=3 if home == "A" else 1,
                   away_goals=0 if home == "A" else 2,
                   kickoff=start + timedelta(days=7 * i))
        )
    return results


def test_fit_league_recovers_stronger_attack():
    results = _synthetic_results()
    as_of = results[-1].kickoff + timedelta(days=1)
    fit = fit_league(results, as_of, iterations=120)
    assert fit.attack["A"] > fit.attack["B"]
    assert fit.defence["B"] < fit.defence["A"]


def test_elo_orders_teams_and_form_effect_is_bounded():
    results = _synthetic_results()
    assert fit_elo(results)["A"] > fit_elo(results)["B"]
    assert abs(form_effect(10.0)) <= 0.10
    assert form_effect(None) == 0.0


def test_load_results_never_uses_future_matches(tmp_path):
    conn = _db(tmp_path, "results.sqlite3")
    now = datetime.now(timezone.utc).isoformat()
    registry = TeamRegistry()
    registry.add_team(conn, "x-league:a", "Alpha", now)
    registry.add_team(conn, "x-league:b", "Beta", now)
    registry.add_alias(conn, "Alpha", "x-league:a", now, competition_id="x league")
    registry.add_alias(conn, "Beta", "x-league:b", now, competition_id="x league")
    for i in range(25):
        conn.execute(
            "INSERT INTO fixtures(fixture_id, competition_id, home_team_id, away_team_id, kickoff_utc, "
            "status, home_score, away_score, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"f{i}", "x league", "x-league:a", "x-league:b",
             f"2024-01-{i + 1:02d}T12:00:00+00:00", "finished", 2, 0, now, now),
        )
    conn.commit()
    registry.load(conn)
    results = load_results(conn, "x league", "2024-01-10T00:00:00+00:00")
    assert len(results) == 9
    assert all(r.kickoff < datetime(2024, 1, 10, tzinfo=timezone.utc) for r in results)


# ---------------------------------------------------------------------------
# Modèle de buts et marchés
# ---------------------------------------------------------------------------
def test_score_grid_is_normalised_and_positive():
    grid = score_grid(1.6, 1.1, rho=-0.05)
    assert abs(sum(p for _, _, p in grid) - 1.0) < 1e-9
    assert all(p >= 0 for _, _, p in grid)


def test_1x2_probabilities_sum_to_one():
    probs, _, _ = market_probabilities(1.8, 1.0, 0.0)
    assert abs(probs["home_win"] + probs["draw"] + probs["away_win"] - 1.0) < 1e-9


def test_over_thresholds_are_ordered_and_labelled():
    probs, labels, _ = market_probabilities(1.5, 1.2)
    assert probs["over_0_5"] > probs["over_1_5"] > probs["over_2_5"] > probs["over_3_5"]
    assert labels["over_0_5"] == "Plus de 0.5 buts"
    assert labels["over_2_5"] == "Plus de 2.5 buts"
    assert "2.5" not in labels["over_0_5"]
    assert set(MARKET_LABELS) >= {"over_0_5", "over_2_5", "under_2_5", "btts_yes"}


def test_selection_settlement_rules():
    assert selection_settles("over_0_5", "over_0_5", 1, 0) is True
    assert selection_settles("over_0_5", "over_0_5", 0, 0) is False
    assert selection_settles("over_2_5", "over_2_5", 2, 1) is True
    assert selection_settles("over_2_5", "over_2_5", 1, 1) is False
    assert selection_settles("home_win", "home_win", 2, 1) is True
    assert selection_settles("unknown", "unknown", 1, 1) is None


def test_rho_is_bounded_and_requires_enough_history():
    assert estimate_rho([], []) == 0.0
    results = _synthetic_results(220)
    lambdas = [(1.6, 1.0)] * len(results)
    assert -0.2 <= estimate_rho(results, lambdas) <= 0.2


# ---------------------------------------------------------------------------
# Fusion joueurs <-> équipes
# ---------------------------------------------------------------------------
class _FakeProfile:
    def __init__(self, contribution, start, minutes=900, availability="available", reliability=0.7):
        self.player_key = f"fake-{id(self)}"
        self.display_name = "Fake"
        self.position_group = "midfielder"
        self.position = "MF"
        self.contribution = contribution
        self.start_probability = start
        self.season = type("S", (), {"minutes": minutes, "matches": 10})()
        self.availability = availability
        self.reliability = reliability
        self.recent_minutes_mean = 90.0

    @property
    def expected_minutes(self):
        factor = {"out": 0.0, "suspended": 0.0, "doubtful": 0.5}.get(self.availability, 1.0)
        return self.recent_minutes_mean * (self.start_probability or 0.0) * factor


def test_capacity_is_zero_delta_on_reference_lineup():
    squad = [_FakeProfile(0.4, 1.0) for _ in range(11)]
    current, reference, used, reliability = _capacity(squad)
    assert used == 11
    # XI probable == XI de référence => écart nul : pas de double comptage.
    assert current == pytest.approx(reference)
    assert reliability == pytest.approx(0.7)


def test_capacity_drops_when_star_is_unavailable():
    squad = [_FakeProfile(0.5, 1.0) for _ in range(11)]
    baseline, _, _, _ = _capacity(squad)
    squad[0].availability = "out"
    without, _, _, _ = _capacity(squad)
    assert without < baseline
    squad[0].availability = "available"
    assert _capacity(squad)[0] == pytest.approx(baseline)


def _fusion_db(tmp_path):
    conn = _db(tmp_path, "fusion.sqlite3")
    now = datetime.now(timezone.utc).isoformat()
    registry = TeamRegistry()
    registry.add_team(conn, "lg:a", "Alpha", now)
    registry.add_team(conn, "lg:b", "Beta", now)
    registry.add_alias(conn, "Alpha", "lg:a", now, competition_id="lg")
    registry.add_alias(conn, "Beta", "lg:b", now, competition_id="lg")
    for i in range(24):
        conn.execute(
            "INSERT INTO fixtures(fixture_id, competition_id, home_team_id, away_team_id, kickoff_utc, "
            "status, home_score, away_score, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"f{i}", "lg", "lg:a" if i % 2 == 0 else "lg:b", "lg:b" if i % 2 == 0 else "lg:a",
             f"2024-{1 + i // 10:02d}-{1 + i % 20:02d}T12:00:00+00:00", "finished", 2, 1, now, now),
        )
    for team, prefix in (("lg:a", "a"), ("lg:b", "b")):
        for index in range(11):
            key = f"{prefix}{index}"
            conn.execute(
                "INSERT INTO players(player_key, display_name, position, position_group, canonical_team_id, "
                "created_at, updated_at, last_seen_at, entity_type) VALUES (?,?,?,?,?,?,?,?, 'player')",
                (key, f"Player {key}", "FW" if index > 6 else "MF",
                 "attacker" if index > 6 else "midfielder", team, now, now, now),
            )
            for day in range(1, 11):
                kickoff = f"2024-03-{day:02d}"
                collected = f"2024-03-{day:02d}T23:00:00+00:00"
                conn.execute(
                    "INSERT INTO player_match_stats(player_key, fixture_date, competition_name, team_name, "
                    "stats_json, observed_at, captured_at) VALUES (?,?,?,?,?,?,?)",
                    (key, kickoff, "LG", "Alpha" if team == "lg:a" else "Beta",
                     '{"minutes": 90, "goals": 0.2, "assists": 0.1}', collected, collected),
                )
    conn.commit()
    registry.load(conn)
    return conn, registry


MATCH = {"id": "m1", "competition": "LG", "home_team": "Alpha", "away_team": "Beta",
         "kickoff": "2024-12-31T00:00:00+00:00"}


def test_fusion_is_active_and_direction_is_logical(tmp_path):
    conn, registry = _fusion_db(tmp_path)
    context = build_context(conn, MATCH, registry=registry, persist=False)
    assert context.mode == "individual_collective"
    assert context.delta_attack_home == pytest.approx(0.0, abs=1e-9)
    # XI identique à la référence : la fusion ne doit pas être annoncée active.
    assert context.fusion_active is False
    assert context.fusion_reason == "xi_identical_to_reference"
    assert context.as_dict()["fusion"]["active"] is False
    home_lambda, away_lambda = context.lambdas()
    assert home_lambda > 0 and away_lambda > 0


def test_absence_reduces_expected_goals(tmp_path):
    conn, registry = _fusion_db(tmp_path)
    baseline = build_context(conn, MATCH, registry=registry, persist=False).lambdas()[0]
    conn.execute(
        "INSERT INTO availability_events(player_key, team_id, event_type, status, start_date, "
        "source, reliability, observed_at) VALUES ('a10','lg:a','injury','out','2024-03-01','test',1.0,?)",
        # Information connue avant le coup d'envoi : sinon elle est ignorée
        # (protection anti-fuite), ce qu'un autre test vérifie.
        ("2024-06-01T00:00:00+00:00",),
    )
    conn.commit()
    reduced = build_context(conn, MATCH, registry=registry, persist=False)
    assert reduced.delta_attack_home < 0
    assert reduced.lambdas()[0] < baseline


def test_absence_known_after_kickoff_is_ignored(tmp_path):
    conn, registry = _fusion_db(tmp_path)
    baseline = build_context(conn, MATCH, registry=registry, persist=False).lambdas()[0]
    conn.execute(
        "INSERT INTO availability_events(player_key, team_id, event_type, status, start_date, "
        "source, reliability, observed_at) VALUES ('a10','lg:a','injury','out','2024-03-01','test',1.0,?)",
        ("2025-02-01T00:00:00+00:00",),
    )
    conn.commit()
    after = build_context(conn, MATCH, registry=registry, persist=False)
    # L'information est postérieure au match : elle ne doit pas l'influencer.
    assert after.delta_attack_home == pytest.approx(0.0, abs=1e-9)
    assert after.lambdas()[0] == pytest.approx(baseline)


def test_missing_player_data_degrades_to_collective_only(tmp_path):
    conn, registry = _fusion_db(tmp_path)
    conn.execute("DELETE FROM player_match_stats")
    conn.commit()
    match = dict(MATCH, kickoff="2025-06-30T00:00:00+00:00")
    context = build_context(conn, match, registry=registry, persist=False)
    assert context.mode == "collective_only"
    assert context.delta_attack_home == 0.0
    assert any("insuffisantes" in note for note in context.notes)


def test_unresolved_identity_abstains(tmp_path):
    conn, registry = _fusion_db(tmp_path)
    match = dict(MATCH, home_team="Inconnu FC")
    context = build_context(conn, match, registry=registry, persist=False)
    assert context.mode == "insufficient_data"
    assert context.abstain_reason == "identity_unresolved"


# ---------------------------------------------------------------------------
# Journal des prédictions
# ---------------------------------------------------------------------------
def _prediction():
    probs, labels, _ = market_probabilities(1.8, 1.0)
    return {
        "market_probabilities": probs,
        "market_labels": labels,
        "model": {"name": "test", "version": "v1", "training_cutoff": "2024-01-01T00:00:00+00:00"},
    }


# Coup d'envoi futur : une prédiction live ne peut pas être enregistrée après
# le début du match (garde de `record_predictions`).
_FUTURE = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
JOURNAL_MATCH = {"id": "m1", "competition": "Ligue 1", "home_team": "Paris SG",
                 "away_team": "Lyon", "kickoff": _FUTURE}


def test_journal_records_once_and_settles(tmp_path):
    conn = _db(tmp_path, "journal.sqlite3")
    assert record_predictions(conn, JOURNAL_MATCH, _prediction()) > 0
    first = conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0]
    # Même version : aucune duplication (contrainte d'unicité).
    record_predictions(conn, JOURNAL_MATCH, _prediction())
    assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == first

    settled = settle_fixture(conn, JOURNAL_MATCH, 2, 1)
    assert settled == first
    summary = journal_summary(conn)
    assert summary["predictions"] == first
    assert summary["settled"] == first
    assert summary["brier"] is not None and summary["log_loss"] is not None
    # Règlement idempotent.
    assert settle_fixture(conn, JOURNAL_MATCH, 2, 1) == first
    assert conn.execute("SELECT COUNT(*) FROM prediction_outcomes").fetchone()[0] == first


def test_journal_versioning_keeps_history(tmp_path):
    conn = _db(tmp_path, "journal2.sqlite3")
    record_predictions(conn, JOURNAL_MATCH, _prediction())
    changed = _prediction()
    changed["model"]["version"] = "v2"
    record_predictions(conn, JOURNAL_MATCH, changed)
    versions = {r[0] for r in conn.execute("SELECT DISTINCT model_version FROM predictions")}
    assert versions == {"v1", "v2"}


def test_fixture_key_is_stable_across_sources():
    a = {"competition": "Ligue 1", "home_team": "Paris SG", "away_team": "Lyon",
         "kickoff": "2024-05-01T19:00:00+00:00"}
    b = dict(a, id="autre-source")
    assert fixture_key(a) == fixture_key(b)
