"""Tests de l'audit qualité du staging (phase 2), sans réseau.

Les bases sont créées en mémoire ou dans un répertoire temporaire : aucune
écriture dans le staging réel ni dans la base principale.
"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from backend.app.sources import quality, store


@pytest.fixture()
def conn(tmp_path):
    database = store.connect(tmp_path / "staging.sqlite3")
    yield database
    database.close()


def add_match(conn, source_id, external_id, home, away, kickoff, score=(1, 0),
              competition="Test League", country="England", season="2025-2026",
              ht=None, status="finished"):
    store.upsert_match(conn, source_id, {
        "external_id": external_id,
        "competition_external": competition,
        "competition": competition,
        "country": country,
        "season": season,
        "kickoff_utc": kickoff,
        "home_team": home,
        "away_team": away,
        "home_goals": score[0] if score else None,
        "away_goals": score[1] if score else None,
        "home_ht": (ht or (None, None))[0],
        "away_ht": (ht or (None, None))[1],
        "status": status,
        "published_at": "2026-01-01",
    })


def add_events(conn, source_id, external_id, minutes, event_type="goal", player=None):
    store.replace_events(conn, source_id, external_id, [
        {"minute": m, "event_type": event_type, "team": None, "player": player,
         "assist": None, "detail": None} for m in minutes
    ])


# ------------------------------------------------------------ normalisation
def test_normalize_team_strips_accents_and_club_tokens():
    assert quality.normalize_team("1. FC Köln") == "koln"
    assert quality.normalize_team("FC Bayern München") == "bayernmunchen"
    assert quality.normalize_team("VfB Stuttgart") == "stuttgart"
    assert quality.normalize_team("Paris Saint-Germain") == "parissaintgermain"


def test_team_flags_distinguish_women_reserves_and_youth():
    assert quality.team_flags("Lyon W")["female"] is True
    assert quality.team_flags("Hannover II")["reserve"] is True
    assert quality.team_flags("Arsenal U21")["youth"] is True
    assert quality.team_flags("Arsenal") == {"female": False, "reserve": False, "youth": False}


def test_normalize_country_maps_codes():
    assert quality.normalize_country("DE") == "Germany"
    assert quality.normalize_country("Germany") == "Germany"
    assert quality.normalize_country("Narnia") == "Narnia"


# --------------------------------------------------------------- regroupement
def _group_of(conn, home, away):
    matches = quality.load_matches(conn)
    groups = [quality.classify_group(g) for g in quality.build_groups(matches)]
    wanted = [quality.normalize_team(home), quality.normalize_team(away)]
    return [g for g in groups if g["pair"] == wanted]


def test_same_kickoff_is_confident(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z")
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z", country="Germany")
    groups = _group_of(conn, "Bayern", "Dortmund")
    assert len(groups) == 1 and groups[0]["kind"] == "confident"


def test_small_kickoff_offset_stays_confident(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z")
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-10T14:40:00Z", country="Germany")
    assert _group_of(conn, "Bayern", "Dortmund")[0]["kind"] == "confident"


def test_moderate_offset_is_probable_not_confident(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z")
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-10T16:00:00Z", country="Germany")
    group = _group_of(conn, "Bayern", "Dortmund")[0]
    assert group["kind"] == "probable"


def test_different_dates_are_ambiguous(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z")
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-11T14:30:00Z", country="Germany")
    group = _group_of(conn, "Bayern", "Dortmund")[0]
    assert group["kind"] == "ambiguous"


def test_duplicate_inside_one_source_is_flagged(conn):
    add_match(conn, "football_charts", "f1", "Red Star", "Rodez", "2026-05-12T18:00:00Z")
    add_match(conn, "football_charts", "f2", "Red Star FC", "Rodez", "2026-05-12T18:00:00Z")
    group = _group_of(conn, "Red Star", "Rodez")[0]
    assert group["kind"] == "internal_duplicate"
    assert group["rows"] == 2
    assert {d["external_id"] for d in group["row_details"]} == {"f1", "f2"}


def test_score_is_never_an_identity_criterion(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z", score=(2, 1))
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z",
              score=(0, 0), country="Germany")
    group = _group_of(conn, "Bayern", "Dortmund")[0]
    assert group["kind"] == "confident"
    assert group["score_consistent"] is False


def test_reconcile_arithmetic_is_coherent(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z")
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z", country="Germany")
    add_match(conn, "football_charts", "f2", "Lyon", "Nice", "2026-02-10T18:00:00Z", country="France")
    report = quality.reconcile(quality.load_matches(conn))
    assert report["raw_records"] == 3
    assert report["confident_groups"] == 1
    assert report["collapsible_rows_confident"] == 1
    assert report["unique_matches_conservative"] == 2
    assert report["unique_matches_with_probable"] <= report["unique_matches_conservative"]


# ------------------------------------------------------------------ événements
def test_event_duplicates_are_classified_not_merged(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z", score=(2, 0))
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z",
              score=(2, 0), country="Germany")
    add_events(conn, "football_charts", "f1", [45, 90])
    add_events(conn, "openligadb", "o1", [46, 91])
    result = quality.duplicate_events_between_sources(conn)
    assert result["linked_matches_with_scoring_events"] == 1
    assert result["added_time_or_rounding_convention"] == 1
    assert result["examples"][0]["merged"] is False
    assert conn.execute("SELECT COUNT(*) FROM source_match_events").fetchone()[0] == 4


def test_missing_timeline_in_one_source_is_reported(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z", score=(1, 0))
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z",
              score=(1, 0), country="Germany")
    add_events(conn, "football_charts", "f1", [30])
    result = quality.duplicate_events_between_sources(conn)
    assert result["examples"][0]["classification"] == "missing_timeline_in_one_source"


def test_minute_anomalies_never_invent_a_minute(conn):
    add_match(conn, "openligadb", "o1", "A", "B", "2026-01-10T14:30:00Z", score=(2, 0))
    add_events(conn, "openligadb", "o1", [None, None])
    add_match(conn, "football_charts", "f1", "C", "D", "2026-01-10T14:30:00Z", score=(1, 1))
    add_events(conn, "football_charts", "f1", [12])
    report = quality.minute_anomalies(conn)
    assert report["buckets"]["all_minutes_missing"] == 1
    assert report["buckets"]["event_count_differs_from_score"] == 1
    minutes = [r[0] for r in conn.execute(
        "SELECT minute FROM source_match_events WHERE source_id='openligadb'")]
    assert minutes == [None, None]


# ------------------------------------------------------------------- conflits
def _fake_main(tmp_path, rows):
    path = tmp_path / "main.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE historical_matches (id TEXT PRIMARY KEY, competition TEXT,"
                 " home_team TEXT, away_team TEXT, kickoff TEXT, home_score INTEGER,"
                 " away_score INTEGER, data_source TEXT, updated_at TEXT)")
    for row in rows:
        conn.execute("INSERT INTO historical_matches VALUES (?,?,?,?,?,?,?,?,?)", row)
    conn.commit()
    conn.close()
    return path


def test_conflict_dossier_detects_half_time_hypothesis(conn, tmp_path):
    add_match(conn, "football_charts", "f1", "Bristol Rovers", "Bromley",
              "2025-12-26T15:00:00Z", score=(2, 3), ht=(2, 0))
    conn.execute(
        "INSERT INTO source_conflicts(source_id, source_external_id, home_team, away_team,"
        " kickoff_utc, source_home_goals, source_away_goals, main_home_goals, main_away_goals,"
        " main_competition, detected_at) VALUES ('football_charts','f1','Bristol Rovers',"
        "'Bromley','2025-12-26T15:00:00Z',2,3,2,0,'Angleterre · League Two','2026-01-01')")
    conn.commit()
    main = _fake_main(tmp_path, [("m1", "Angleterre · League Two", "Bristol Rovers", "Bromley",
                                  "2025-12-26T15:00:00Z", 2, 0, "espn", "2026-01-02")])
    dossier = quality.conflict_dossier(conn, main)
    entry = dossier["dossier"][0]
    assert entry["sources"]["main_database"]["score"] == [2, 0]
    assert dossier["main_equals_source_half_time"] == 1
    assert entry["resolution"] == "unresolved"
    assert dossier["resolved"] == 0


def test_competition_control_does_not_fake_evidence(conn, tmp_path):
    add_match(conn, "football_charts", "f1", "Casa Pia", "Rio Ave", "2026-05-16T17:00:00Z",
              score=(1, 1), ht=(1, 0), competition="Primeira Liga", country="Portugal")
    conn.execute(
        "INSERT INTO source_conflicts(source_id, source_external_id, home_team, away_team,"
        " kickoff_utc, source_home_goals, source_away_goals, main_home_goals, main_away_goals,"
        " main_competition, detected_at) VALUES ('football_charts','f1','Casa Pia','Rio Ave',"
        "'2026-05-16T17:00:00Z',1,1,2,1,'Portugal · Primeira Liga','2026-01-01')")
    conn.commit()
    main = _fake_main(tmp_path, [("m1", "Portugal · Primeira Liga", "Casa Pia", "Rio Ave",
                                  "2026-05-16T17:00:00Z", 2, 1, "espn", "2026-01-02")])
    dossier = quality.conflict_dossier(conn, main)
    control = [h for h in dossier["dossier"][0]["hypotheses"] if h["kind"] == "control"][0]
    assert control["supported"] is False, "les libellés de compétition équivalents ne sont pas un conflit"
    assert dossier["dossier"][0]["conclusion"] == "aucune preuve suffisante"


# --------------------------------------------------------------------- équipes
def test_team_candidates_require_same_country(conn):
    add_match(conn, "football_charts", "f1", "Bayern", "Dortmund", "2026-01-10T14:30:00Z",
              competition="Bundesliga", country="Germany")
    add_match(conn, "openligadb", "o1", "Bayern", "Dortmund", "2026-01-17T14:30:00Z",
              competition="1. Bundesliga", country="DE")
    add_match(conn, "football_charts", "f2", "Sporting", "Porto", "2026-01-10T20:00:00Z",
              competition="Primeira Liga", country="Portugal")
    catalogue = quality.team_catalogue(conn)
    report = quality.team_candidates(catalogue)
    assert report["exact_cross_source"] >= 1
    names = {e["normalized"] for e in report["exact_examples"]}
    assert "bayern" in names


def test_women_teams_are_not_fuzzy_matched_with_men(conn):
    add_match(conn, "football_charts", "f1", "Lyon W", "Nice W", "2026-01-10T14:30:00Z",
              competition="Division 1 Women", country="France")
    add_match(conn, "football_charts", "f2", "Lyon", "Nice", "2026-01-11T14:30:00Z",
              competition="Ligue 1", country="France")
    catalogue = quality.team_catalogue(conn)
    report = quality.team_candidates(catalogue)
    pairs = {(f["left"], f["right"]) for f in report["fuzzy_examples"]}
    assert ("football_charts:Lyon W", "football_charts:Lyon") not in pairs


# ------------------------------------------------------------------- touchline
def test_touchline_breakdown_keeps_predictions_flagged(conn):
    players = [{"player_external": i, "player_name": f"P{i}", "position": "MID",
                "is_starter": 1 if i <= 11 else 0} for i in range(1, 21)]
    store.upsert_lineups(conn, "touchlinewire", "arsenal", None, "4-3-3", players,
                         is_predicted=True)
    store.upsert_availability(conn, "touchlinewire", [
        {"player_external": 1, "player_name": "P1", "club_external": "arsenal",
         "status": "injured", "chance_of_playing": 0}])
    report = quality.touchline_breakdown(conn)
    assert report["lineup_rows"] == 20
    assert report["unique_players"] == 20
    assert report["starters_rows"] == 11
    assert report["all_predicted"] is True
    assert report["any_official"] is False
    assert report["players_both_predicted_and_unavailable"] == 1


# -------------------------------------------------------------------- payloads
def test_payload_integrity_detects_hash_mismatch_and_markers(conn, tmp_path):
    conn.execute(
        "INSERT INTO source_raw_payloads(source_id, endpoint, params, fetched_at, http_status,"
        " sha256, bytes, body) VALUES ('x','/a','{}','2026-01-01',200,?,8,?)",
        (hashlib.sha256(b'{"ok": 1}').hexdigest(), '{"ok": 1}'))
    conn.execute(
        "INSERT INTO source_raw_payloads(source_id, endpoint, params, fetched_at, http_status,"
        " sha256, bytes, body) VALUES ('y','/b','{}','2026-01-01',200,'deadbeef',10,"
        "'{\"bad\": 1}')")
    conn.execute(
        "INSERT INTO source_raw_payloads(source_id, endpoint, params, fetched_at, http_status,"
        " sha256, bytes, body) VALUES ('z','/c','{}','2026-01-01',200,'abc',22,"
        "'[texte 9800279 octets]')")
    conn.commit()
    report = quality.payload_integrity(conn, tmp_path)
    assert report["hash_mismatches"] == 1
    assert report["marker_only_payloads"] == 1
    assert report["payloads_total"] == 3


def test_quality_analysis_never_writes_to_staging(conn):
    add_match(conn, "football_charts", "f1", "A", "B", "2026-01-10T14:30:00Z")
    before = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("source_matches", "source_match_events", "source_conflicts")}
    quality.reconcile(quality.load_matches(conn))
    quality.minute_anomalies(conn)
    quality.team_candidates(quality.team_catalogue(conn))
    after = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
    assert before == after


def test_runner_refuses_live_staging_path():
    from scripts import matchiq_sources_quality as runner

    assert Path(runner.LIVE_STAGING).name == "matchiq_sources.sqlite3"
    with pytest.raises(SystemExit):
        runner.main(["--staging", "backend/matchiq_sources.sqlite3"])
