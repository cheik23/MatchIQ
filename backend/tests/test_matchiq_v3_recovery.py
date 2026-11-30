from __future__ import annotations

import json
from datetime import datetime, timezone

from backend.app.main import create_app
from backend.app.v2.db import connect
from backend.app.v2.journal import fixture_key
from backend.app.v3.recovery import (
    apply_result_plan,
    build_result_plan,
    classify_unscored,
    link_player_statistics,
    seed_resolution,
    store_availability_events,
    store_fixture_lineups,
)

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)

EXTRA_DDL = """
CREATE TABLE IF NOT EXISTS matchiq_match_sources (
  entity_type TEXT NOT NULL, match_id TEXT NOT NULL, source TEXT NOT NULL,
  source_label TEXT NOT NULL, external_id TEXT NOT NULL, source_scope TEXT,
  identifier_kind TEXT NOT NULL, registered_at TEXT NOT NULL, last_seen_at TEXT,
  record_updated_at TEXT,
  PRIMARY KEY(entity_type, source, external_id),
  UNIQUE(entity_type, match_id, source)
);
CREATE TABLE IF NOT EXISTS matchiq_match_observations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, entity_type TEXT NOT NULL, match_id TEXT NOT NULL,
  source TEXT NOT NULL, source_label TEXT NOT NULL, external_id TEXT NOT NULL,
  field_name TEXT NOT NULL, value_json TEXT NOT NULL, observed_at TEXT NOT NULL,
  record_updated_at TEXT, observation_kind TEXT NOT NULL DEFAULT 'baseline'
);
CREATE TABLE IF NOT EXISTS matchiq_match_conflicts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, entity_type TEXT NOT NULL, match_id TEXT NOT NULL,
  field_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', details_json TEXT NOT NULL,
  detected_at TEXT NOT NULL, resolved_at TEXT, resolution_source TEXT, resolution_value_json TEXT
);
CREATE TABLE IF NOT EXISTS players (
  player_key TEXT PRIMARY KEY, display_name TEXT, position TEXT, position_group TEXT,
  canonical_team_id TEXT, created_at TEXT, updated_at TEXT, last_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS player_match_stats (
  source TEXT NOT NULL, fixture_external_id TEXT NOT NULL, player_key TEXT NOT NULL,
  fixture_date TEXT, competition_id TEXT, competition_name TEXT, season INTEGER,
  team_name TEXT, stats_json TEXT NOT NULL, raw_json TEXT NOT NULL, captured_at TEXT NOT NULL,
  fixture_key TEXT, observed_at TEXT, reliability REAL,
  PRIMARY KEY(source, fixture_external_id, player_key)
);
"""


def _db(tmp_path):
    db = tmp_path / "recovery.sqlite3"
    create_app(db)
    with connect(db) as conn:
        conn.executescript(EXTRA_DDL)
        conn.commit()
    return db


def _fixture(conn, *, match_id="espn-eng.1-999", home="Arsenal", away="Chelsea",
             kickoff="2026-11-10T15:00:00+00:00", home_score=None, away_score=None):
    conn.execute(
        "INSERT INTO matches(id, competition, home_team, away_team, kickoff, "
        "home_score, away_score, data_source, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (match_id, "Angleterre · Premier League", home, away, kickoff,
         home_score, away_score, "espn", NOW.isoformat()),
    )
    conn.commit()


def _result(home_score=2, away_score=1):
    return {
        "id": "espn-eng.1-999",
        "competition": "Europe · Premier League",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "kickoff": "2026-11-10T15:00:00+00:00",
        "home_score": home_score,
        "away_score": away_score,
        "espn_status": "post",
        "espn_completed": True,
        "data_source": "espn",
        "updated_at": NOW.isoformat(),
    }


def _fpl_row(player_key, team, *, was_home, fixture="fpl-test", kickoff="2026-08-21T19:00:00Z",
             home_score=3, away_score=0):
    raw = {
        "fixture": 900001,
        "kickoff_time": kickoff,
        "was_home": was_home,
        "team_h_score": home_score,
        "team_a_score": away_score,
    }
    return (
        "fpl", fixture, player_key, kickoff, "premier-league", "Premier League",
        2026, team, "{}", json.dumps(raw), NOW.isoformat(), None, NOW.isoformat(), 1.0,
    )


def test_fpl_fixture_is_promoted_then_player_rows_are_confirmed(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        conn.executemany(
            "INSERT INTO player_match_stats"
            "(source, fixture_external_id, player_key, fixture_date, competition_id, "
            "competition_name, season, team_name, stats_json, raw_json, captured_at, "
            "fixture_key, observed_at, reliability) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                _fpl_row("fpl:1", "Arsenal", was_home=True, fixture="fpl:test"),
                _fpl_row("fpl:2", "Coventry City", was_home=False, fixture="fpl:test"),
            ],
        )
        conn.commit()
        result = link_player_statistics(conn, now=NOW)
        assert result["statuses"] == {"confirmed": 2}
        history = conn.execute(
            "SELECT id, home_team, away_team, home_score, away_score FROM historical_matches"
        ).fetchone()
        assert history["id"] == "fpl:test"
        assert (history["home_team"], history["away_team"]) == ("Arsenal", "Coventry City")
        assert (history["home_score"], history["away_score"]) == (3, 0)
        links = conn.execute(
            "SELECT link_status, historical_fixture_key FROM matchiq_player_match_links"
        ).fetchall()
        assert len(links) == 2
        assert all(row["link_status"] == "confirmed" for row in links)


def test_future_fpl_fixture_is_not_promoted(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        conn.executemany(
            "INSERT INTO player_match_stats"
            "(source, fixture_external_id, player_key, fixture_date, competition_id, "
            "competition_name, season, team_name, stats_json, raw_json, captured_at, "
            "fixture_key, observed_at, reliability) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                _fpl_row("fpl:1", "Arsenal", was_home=True, fixture="fpl:test",
                         kickoff="2026-12-01T19:00:00Z", home_score=None, away_score=None),
                _fpl_row("fpl:2", "Chelsea", was_home=False, fixture="fpl:test",
                         kickoff="2026-12-01T19:00:00Z", home_score=None, away_score=None),
            ],
        )
        conn.commit()
        result = link_player_statistics(conn, now=NOW)
        assert conn.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0] == 0
        assert result["statuses"] == {"unresolved": 2}


def test_result_is_imported_then_confirmed_without_overwrite(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        _fixture(conn)
        assert seed_resolution(conn, now=NOW) == 1
        plan = build_result_plan(conn, [_result()], now=NOW)
        assert plan["summary"]["updates"] == 1
        applied = apply_result_plan(conn, plan, now=NOW)
        assert applied["updated"] == 1
        row = conn.execute(
            "SELECT home_score, away_score FROM matches WHERE id='espn-eng.1-999'"
        ).fetchone()
        assert (row["home_score"], row["away_score"]) == (2, 1)
        resolution = conn.execute(
            "SELECT category FROM matchiq_fixture_resolution WHERE match_id='espn-eng.1-999'"
        ).fetchone()
        assert resolution["category"] == "resolved"

        second = build_result_plan(conn, [_result()], now=NOW)
        assert second["summary"]["confirmed"] == 1
        apply_result_plan(conn, second, now=NOW)
        row = conn.execute(
            "SELECT home_score, away_score FROM matches WHERE id='espn-eng.1-999'"
        ).fetchone()
        assert (row["home_score"], row["away_score"]) == (2, 1)
        assert conn.execute(
            "SELECT COUNT(*) FROM matchiq_match_observations WHERE match_id='espn-eng.1-999' "
            "AND observation_kind='refresh'"
        ).fetchone()[0] >= 2


def test_divergent_score_is_isolated_and_original_kept(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        _fixture(conn, home_score=0, away_score=0)
        plan = build_result_plan(conn, [_result(3, 2)], now=NOW)
        assert plan["summary"]["conflicts"] == 1
        applied = apply_result_plan(conn, plan, now=NOW)
        assert applied["conflicts"] == 1
        row = conn.execute(
            "SELECT home_score, away_score FROM matches WHERE id='espn-eng.1-999'"
        ).fetchone()
        assert (row["home_score"], row["away_score"]) == (0, 0)
        conflicts = conn.execute(
            "SELECT field_name, status FROM matchiq_match_conflicts WHERE match_id='espn-eng.1-999'"
        ).fetchall()
        assert {row["field_name"] for row in conflicts} == {"home_score", "away_score"}
        assert all(row["status"] == "open" for row in conflicts)


def test_result_without_fixture_creates_historical_row_once(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        plan = build_result_plan(conn, [_result()], now=NOW)
        assert plan["summary"]["new_historical"] == 1
        applied = apply_result_plan(conn, plan, now=NOW)
        assert applied["historical_inserted"] == 1
        rows = conn.execute(
            "SELECT id, home_score, away_score, data_source FROM historical_matches "
            "WHERE home_team='Arsenal' AND away_team='Chelsea'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["id"].startswith("recovered:")
        assert (rows[0]["home_score"], rows[0]["away_score"]) == (2, 1)

        again = build_result_plan(conn, [_result()], now=NOW)
        assert again["summary"]["already_in_history"] == 1
        apply_result_plan(conn, again, now=NOW)
        assert conn.execute(
            "SELECT COUNT(*) FROM historical_matches WHERE home_team='Arsenal' AND away_team='Chelsea'"
        ).fetchone()[0] == 1


def test_player_links_have_three_distinct_levels(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        _fixture(conn)
        historical = {
            "competition": "Angleterre · Premier League",
            "home_team": "Arsenal",
            "away_team": "Chelsea",
            "kickoff": "2026-11-10T15:00:00+00:00",
        }
        conn.execute(
            "INSERT INTO historical_matches(id, competition, home_team, away_team, "
            "kickoff, home_score, away_score, data_source, updated_at) "
            "VALUES ('h1',?,?,?,?,2,1,'test',?)",
            (historical["competition"], historical["home_team"], historical["away_team"],
             historical["kickoff"], NOW.isoformat()),
        )
        exact_key = fixture_key(historical)
        rows = [
            ("fpl", "p1", "Arsenal", "2026-11-10", exact_key),
            ("fpl", "p2", "Arsenal", "2026-11-10", "different-key"),
            ("fpl", "p3", "Arsenal", "2026-11-11", "different-key"),
        ]
        for player in ('p1', 'p2', 'p3'):
            conn.execute(
                "INSERT INTO players(player_key, display_name) VALUES (?,?)",
                (player, player),
            )
        for source, player, team, day, key in rows:
            conn.execute(
                "INSERT INTO player_match_stats(source, fixture_external_id, player_key, "
                "fixture_date, competition_id, competition_name, season, team_name, "
                "stats_json, raw_json, captured_at, fixture_key, observed_at, reliability) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (source, "123", player, day, "comp", "Premier League", "2026",
                 team, "{}", "{}", NOW.isoformat(), key, NOW.isoformat(), 0.9),
            )
        conn.commit()
        result = link_player_statistics(conn, now=NOW)
        assert result["statuses"] == {"confirmed": 1, "probable": 1, "unresolved": 1}
        assert conn.execute(
            "SELECT COUNT(*) FROM matchiq_player_match_links"
        ).fetchone()[0] == 3


def test_availability_is_sourced_and_deduplicated(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        _fixture(conn, home="Arsenal", away="Chelsea")
        conn.execute(
            "INSERT INTO players(player_key, display_name, canonical_team_id) VALUES (?,?,?)",
            ("fpl:1", "A. Player", "england-premier-league:arsenal"),
        )
        conn.commit()
        match = dict(conn.execute("SELECT * FROM matches").fetchone())
        injury = [{
            "player": {"id": 77, "name": "A. Player", "reason": "Knee Injury"},
            "team": {"name": "Arsenal"},
        }]
        first = store_availability_events(conn, match, injury, observed_at=NOW)
        second = store_availability_events(conn, match, injury, observed_at=NOW)
        assert first == {"inserted": 1}
        assert second == {"updated": 1}
        row = conn.execute(
            "SELECT player_key, team_id, event_type, status, source FROM availability_events"
        ).fetchone()
        assert tuple(row) == ("fpl:1", "england-premier-league:arsenal", "injury", "out", "API-Football")
        assert conn.execute("SELECT COUNT(*) FROM availability_events").fetchone()[0] == 1


def test_lineups_only_store_published_xi(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        _fixture(conn, home="Arsenal", away="Chelsea")
        conn.execute(
            "INSERT INTO players(player_key, display_name, canonical_team_id) VALUES (?,?,?)",
            ("fpl:2", "B. Starter", "england-premier-league:arsenal"),
        )
        conn.commit()
        result = store_fixture_lineups(conn, "espn-eng.1-999", [{
            "team": {"name": "Arsenal"},
            "startXI": [{"player": {"id": 88, "name": "B. Starter", "pos": "G"}}],
            "substitutes": [],
        }], observed_at=NOW)
        assert result == {"starters": 1}
        row = conn.execute("SELECT player_key, is_starter, status FROM lineups").fetchone()
        assert tuple(row) == ("fpl:2", 1, "confirmed")
