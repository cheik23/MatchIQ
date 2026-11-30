import json
import sqlite3
from datetime import datetime, timedelta, timezone

from backend.app.strikerapi_analysis import (
    _american_to_decimal,
    enrich_report_with_cached_odds,
    lookup_cached_schedule_odds,
    cached_source_status,
)


def make_database(path, games, age_hours=1):
    captured = (
        datetime.now(timezone.utc) - timedelta(hours=age_hours)
    ).isoformat()
    with sqlite3.connect(path) as conn:
        conn.execute("""
            CREATE TABLE matchiq_strikerapi_cache (
                cache_key TEXT PRIMARY KEY,
                tool TEXT NOT NULL,
                params_json TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                credits_used INTEGER,
                credits_remaining INTEGER
            )
        """)
        conn.execute("""
            INSERT INTO matchiq_strikerapi_cache
                (cache_key, tool, params_json, payload_json, captured_at,
                 credits_used, credits_remaining)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            "get_schedule:{'days': 7}",
            "get_schedule",
            '{"days": 7}',
            json.dumps({"days": 7, "games": games, "count": len(games)}),
            captured,
            2,
            497,
        ))


def sample_game():
    return {
        "game_id": "401879248",
        "starts_at": "2026-10-31T12:30:00.000Z",
        "status": "scheduled",
        "home": {"name": "Chelsea"},
        "away": {"name": "Manchester United"},
        "line": {
            "books": 8,
            "home_ml": -120,
            "draw_ml": 293,
            "away_ml": 300,
        },
    }


def sample_match():
    return {
        "id": "espn-eng.1-401879248",
        "home_team": "Chelsea",
        "away_team": "Manchester United",
        "kickoff": "2026-10-31T12:30:00+00:00",
        "home_score": None,
        "away_score": None,
    }


def test_american_odds_conversion():
    assert _american_to_decimal(-120) == 1.8333
    assert _american_to_decimal(300) == 4.0
    assert _american_to_decimal(0) is None
    assert _american_to_decimal(None) is None


def test_match_uses_fresh_cached_schedule_without_network(tmp_path):
    db = tmp_path / "test.sqlite3"
    make_database(db, [sample_game()])

    odds = lookup_cached_schedule_odds(db, sample_match())
    assert odds["status"] == "fresh"
    assert odds["game_id"] == "401879248"
    assert odds["odds_decimal"]["home"] == 1.8333
    assert odds["odds_decimal"]["away"] == 4.0
    assert odds["bookmaker_count"] == 8


def test_wrong_fixture_is_not_matched(tmp_path):
    db = tmp_path / "test.sqlite3"
    make_database(db, [sample_game()])

    match = sample_match()
    match["away_team"] = "Arsenal"
    odds = lookup_cached_schedule_odds(db, match)

    assert odds["status"] == "not_in_cache"


def test_stale_odds_are_not_used_for_report(tmp_path):
    db = tmp_path / "test.sqlite3"
    make_database(db, [sample_game()], age_hours=8)

    report = {
        "match": sample_match(),
        "report_text": "Rapport de test.",
        "limitations": [],
        "markets": [],
        "real_odds_available": False,
    }
    result = enrich_report_with_cached_odds(report, sample_match(), db)

    assert result["real_odds_available"] is False
    assert result["strikerapi_odds"]["status"] == "stale"
    assert "NON UTILISÉES" in result["report_text"]


def test_report_receives_fresh_odds_and_source_attribution(tmp_path):
    db = tmp_path / "test.sqlite3"
    make_database(db, [sample_game()])

    report = {
        "match": sample_match(),
        "report_text": (
            "Cotes bookmaker : indisponibles. Aucune value bet réelle "
            "ne peut être classée sans cote datée et comparable."
        ),
        "limitations": ["Aucune cote bookmaker réelle et récente n'est connectée."],
        "markets": [{"market": "home_win", "probability": 0.5}],
        "real_odds_available": False,
    }

    result = enrich_report_with_cached_odds(report, sample_match(), db)

    assert result["real_odds_available"] is True
    assert result["markets"][0]["real_odds"] == 1.8333
    assert "StrikerAPI" in result["report_text"]
    assert all("Aucune cote bookmaker réelle" not in x for x in result["limitations"])


def test_source_status_does_not_call_external_api(tmp_path):
    db = tmp_path / "test.sqlite3"
    make_database(db, [sample_game()], age_hours=1)

    state = cached_source_status(db)
    assert state["odds"]["connected"] is True
    assert state["player_stats"]["connected"] is False
    assert state["strikerapi"]["connected"] is True


def test_report_removes_outdated_odds_claims(tmp_path):
    db = tmp_path / "test.sqlite3"
    make_database(db, [sample_game()])

    report = {
        "match": sample_match(),
        "report_text": (
            "Les cotes, compositions, blessures et statistiques de joueurs "
            "ne sont pas connectées à ce rapport.\n"
            "Modèle non calibré ; aucune cote réelle connectée."
        ),
        "limitations": [],
        "markets": [],
        "real_odds_available": False,
    }

    result = enrich_report_with_cached_odds(report, sample_match(), db)
    text = result["report_text"]

    assert result["real_odds_available"] is True
    assert "aucune cote réelle connectée" not in text.lower()
    assert "ne sont pas connectées à ce rapport" not in text.lower()


def _insert_cached_city_arsenal_game(db):
    from datetime import datetime, timezone
    import json
    import sqlite3

    payload = {
        "game": {
            "game_id": "740916",
            "season": 2025,
            "date": "2026-04-19",
            "starts_at": "2026-04-19T15:30:00.000Z",
            "status": "final",
            "status_detail": "FT",
            "competition": "English Premier League",
            "home": {
                "team_id": "382", "name": "Manchester City", "score": 2
            },
            "away": {
                "team_id": "359", "name": "Arsenal", "score": 1
            },
        },
        "team_stats": [
            {"team_id": "382", "home": True, "xg": 1.81,
             "possession_pct": 58.6, "shots": 15, "shots_on_target": 5},
            {"team_id": "359", "home": False, "xg": 1.37,
             "possession_pct": 41.4, "shots": 9, "shots_on_target": 3},
        ],
        "players": [
            {"player_id": "253989", "name": "Erling Haaland",
             "team_id": "382", "starter": True, "goals": 1,
             "assists": 0, "shots": 5, "shots_on_target": 1}
        ],
        "key_events": [
            {"minute": 65, "type": "goal",
             "player": "Erling Haaland",
             "text": "Goal! Manchester City 2, Arsenal 1."}
        ],
        "odds": [],
    }

    with sqlite3.connect(db) as conn:
        conn.execute("""
            INSERT INTO matchiq_strikerapi_cache
                (cache_key, tool, params_json, payload_json, captured_at,
                 credits_used, credits_remaining)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            'get_game:{"game_id":"740916"}',
            "get_game",
            '{"game_id":"740916"}',
            json.dumps(payload),
            datetime.now(timezone.utc).isoformat(),
            5,
            492,
        ))


def test_cached_strikerapi_game_stats_are_match_specific(tmp_path):
    from backend.app.strikerapi_analysis import lookup_cached_game_stats

    db = tmp_path / "match.sqlite3"
    make_database(db, [sample_game()])
    _insert_cached_city_arsenal_game(db)

    match = {
        "home_team": "Manchester City",
        "away_team": "Arsenal",
        "kickoff": "2026-04-19T15:30:00+00:00",
        "home_score": 2,
        "away_score": 1,
    }

    result = lookup_cached_game_stats(db, match)
    assert result["status"] == "available"
    assert result["game"]["game_id"] == "740916"
    assert result["team_stats"][0]["xg"] == 1.81
    assert result["players"][0]["name"] == "Erling Haaland"


def test_cached_city_arsenal_stats_are_not_reused_for_chelsea(tmp_path):
    from backend.app.strikerapi_analysis import lookup_cached_game_stats

    db = tmp_path / "match.sqlite3"
    make_database(db, [sample_game()])
    _insert_cached_city_arsenal_game(db)

    result = lookup_cached_game_stats(db, sample_match())
    assert result["status"] == "not_in_cache"


def test_report_adds_historical_stats_only_for_exact_match(tmp_path):
    from backend.app.strikerapi_analysis import enrich_report_with_cached_game_stats

    db = tmp_path / "match.sqlite3"
    make_database(db, [sample_game()])
    _insert_cached_city_arsenal_game(db)

    match = {
        "home_team": "Manchester City",
        "away_team": "Arsenal",
        "kickoff": "2026-04-19T15:30:00+00:00",
        "home_score": 2,
        "away_score": 1,
    }
    report = {
        "match": match,
        "report_text": "Statistiques joueurs indisponibles.",
        "limitations": [],
        "player_statistics_available": False,
    }

    result = enrich_report_with_cached_game_stats(report, match, db)

    assert result["player_statistics_available"] is True
    assert result["historical_match_statistics_available"] is True
    assert "Erling Haaland" in result["report_text"]
    assert "ne décrivent pas la forme actuelle" in result["report_text"]


def _insert_status_cache_row(db, tool, payload, age_hours=1):
    captured = (
        datetime.now(timezone.utc) - timedelta(hours=age_hours)
    ).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("""
            INSERT INTO matchiq_strikerapi_cache
                (cache_key, tool, params_json, payload_json, captured_at,
                 credits_used, credits_remaining)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            f"{tool}:status-test:{age_hours}",
            tool,
            "{}",
            json.dumps(payload),
            captured,
            1,
            100,
        ))


def test_source_status_requires_structured_recent_player_stats(tmp_path):
    db = tmp_path / "status.sqlite3"
    make_database(db, [])

    _insert_status_cache_row(
        db,
        "get_player_games",
        {"games": [{"goals": 2, "assists": 1, "minutes": 90}]},
        age_hours=1,
    )

    state = cached_source_status(db)
    assert state["player_stats"]["connected"] is True
    assert state["player_stats"]["fresh"] is True
    assert state["player_stats"]["cache_present"] is True


def test_source_status_does_not_treat_player_profile_as_statistics(tmp_path):
    db = tmp_path / "status.sqlite3"
    make_database(db, [])

    _insert_status_cache_row(
        db,
        "get_player",
        {"player": {"name": "Example Player", "team": "Example FC"}},
        age_hours=1,
    )

    state = cached_source_status(db)
    assert state["player_stats"]["connected"] is False
    assert state["player_stats"]["cache_present"] is False


def test_source_status_marks_old_player_statistics_as_stale(tmp_path):
    db = tmp_path / "status.sqlite3"
    make_database(db, [])

    _insert_status_cache_row(
        db,
        "get_player_games",
        {"games": [{"goals": 2, "assists": 1, "minutes": 90}]},
        age_hours=24 * 8,
    )

    state = cached_source_status(db)
    assert state["player_stats"]["connected"] is False
    assert state["player_stats"]["cache_present"] is True
    assert state["player_stats"]["status"] == "stale_cache"


def _make_api_football_odds_table(db, odds, age_hours=1, status="ok"):
    captured = (
        datetime.now(timezone.utc) - timedelta(hours=age_hours)
    ).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("""
            CREATE TABLE matchiq_odds_cache (
                fixture_id TEXT PRIMARY KEY,
                match_id TEXT NOT NULL,
                odds_json TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                raw_events INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ok'
            )
        """)
        conn.execute("""
            INSERT INTO matchiq_odds_cache
                (fixture_id, match_id, odds_json, captured_at, status)
            VALUES (?, ?, ?, ?, ?)
        """, ("12345", "api-football:12345", json.dumps(odds), captured, status))


def test_source_status_requires_complete_api_football_1x2_odds(tmp_path):
    db = tmp_path / "status.sqlite3"
    make_database(db, [])

    odds = {
        "home": {"odd": 1.8, "market": "Match Winner"},
        "draw": {"odd": 3.5, "market": "Match Winner"},
        "away": {"odd": 4.2, "market": "Match Winner"},
    }
    _make_api_football_odds_table(db, odds)

    state = cached_source_status(db)
    assert state["odds"]["connected"] is True
    assert state["odds"]["api_football_fresh"] is True


def test_source_status_rejects_incomplete_api_football_odds(tmp_path):
    db = tmp_path / "status.sqlite3"
    make_database(db, [])

    odds = {"home": {"odd": 1.8, "market": "Match Winner"}}
    _make_api_football_odds_table(db, odds)

    state = cached_source_status(db)
    assert state["odds"]["connected"] is False
    assert state["odds"]["api_football_fresh"] is False


def test_source_status_rejects_api_football_cache_marked_no_odds(tmp_path):
    db = tmp_path / "status.sqlite3"
    make_database(db, [])

    odds = {
        "home": {"odd": 1.8, "market": "Match Winner"},
        "draw": {"odd": 3.5, "market": "Match Winner"},
        "away": {"odd": 4.2, "market": "Match Winner"},
    }
    _make_api_football_odds_table(db, odds, status="no_odds")

    state = cached_source_status(db)
    assert state["odds"]["connected"] is False



def test_bookmaker_odds_reader_requires_fresh_complete_lines_and_exact_game(tmp_path):
    from datetime import datetime, timezone
    from backend.app.strikerapi_analysis import lookup_cached_bookmaker_odds
    db = tmp_path / "bookmaker_odds.sqlite3"
    make_database(db, [])
    captured = datetime.now(timezone.utc).isoformat()
    payload = {"games": [{"game_id": "g-123", "status": "scheduled", "starts_at": "2099-11-01T20:00:00Z", "books": [
        {"provider": "Book A", "source": "daily", "captured_at": captured,
         "home_ml_open": 110, "draw_ml_open": 220, "away_ml_open": 250,
         "home_ml_close": None, "draw_ml_close": None, "away_ml_close": None},
        {"provider": "Book incomplete", "captured_at": captured,
         "home_ml_open": 110, "draw_ml_open": None, "away_ml_open": 250},
    ]}]}
    _insert_status_cache_row(db, "get_odds", payload, age_hours=1)
    match = {"home_team": "A", "away_team": "B", "kickoff": "2099-11-01T20:00:00Z", "home_score": None, "away_score": None}
    result = lookup_cached_bookmaker_odds(db, match, "g-123")
    assert result["status"] == "fresh"
    assert result["bookmaker_count"] == 1
    assert result["books"][0]["bookmaker"] == "Book A"
    assert result["books"][0]["odds_decimal"]["home"] == 2.1
    assert lookup_cached_bookmaker_odds(db, match, "other-id")["status"] == "not_in_cache"


def test_team_stats_reader_requires_both_exact_teams(tmp_path):
    import json, sqlite3
    from datetime import datetime, timezone
    from backend.app.strikerapi_analysis import lookup_cached_team_stats
    db = tmp_path / "team_stats.sqlite3"
    make_database(db, [])
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db) as conn:
        params = json.dumps({"season": 2026, "league": "ligue1"})
        payload = json.dumps({"season": 2026, "teams": [
            {"team_id": "11", "games": 10, "xg_for": 1.8},
            {"team_id": "22", "games": 10, "xg_for": 1.2},
        ]})
        conn.execute("INSERT INTO matchiq_strikerapi_cache (cache_key,tool,params_json,payload_json,captured_at,credits_used,credits_remaining) VALUES (?,?,?,?,?,?,?)",
                     ("stats:ligue1:2026", "get_team_stats", params, payload, now, 5, 400))
    result = lookup_cached_team_stats(
        db, {"home_team":"Paris", "away_team":"Marseille"},
        {"home":{"team_id":"11"}, "away":{"team_id":"22"}},
    )
    assert result["status"] == "available"
    assert result["home"]["data"]["xg_for"] == 1.8
    assert result["away"]["data"]["xg_for"] == 1.2



def test_bookmaker_odds_can_be_resolved_from_cache_without_automation_payload(tmp_path):
    import json, sqlite3
    from datetime import datetime, timezone
    from backend.app.strikerapi_analysis import enrich_report_with_cached_bookmaker_odds
    db = tmp_path / "cached_only.sqlite3"
    make_database(db, [])
    now = datetime.now(timezone.utc).isoformat()
    payload = {"games": [{"game_id": "g-cache", "starts_at": "2099-11-01T20:00:00Z", "status": "scheduled",
        "home": {"name": "Paris Saint-Germain"}, "away": {"name": "Marseille"},
        "books": [{"provider": "Book A", "captured_at": now, "home_ml_open": 110, "draw_ml_open": 220, "away_ml_open": 250}]}]}
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO matchiq_strikerapi_cache (cache_key,tool,params_json,payload_json,captured_at,credits_used,credits_remaining) VALUES (?,?,?,?,?,?,?)",
                     ("odds-cache", "get_odds", '{"game_id":"g-cache"}', json.dumps(payload), now, 5, 400))
    match = {"home_team": "Paris Saint-Germain", "away_team": "Marseille", "kickoff": "2099-11-01T20:00:00Z"}
    result = enrich_report_with_cached_bookmaker_odds({"report_text":"", "limitations":[]}, match, db)
    assert result["strikerapi_bookmaker_odds"]["status"] == "fresh"
    assert result["real_odds_available"] is True


def test_recent_archive_bookmaker_snapshot_is_fresh_but_final_is_not(tmp_path):
    import json, sqlite3
    from datetime import datetime, timezone
    from backend.app.strikerapi_analysis import lookup_cached_bookmaker_odds

    db = tmp_path / "archive-bookmaker.sqlite3"
    make_database(db, [])
    captured = datetime.now(timezone.utc).isoformat()
    payload = {"games": [{"game_id": "g-archive", "starts_at": "2099-11-01T20:00:00Z",
        "books": [
            {"provider": "Archive Book", "source": "archive", "captured_at": captured,
             "home_ml_open": 110, "draw_ml_open": 220, "away_ml_open": 250},
            {"provider": "Final Book", "source": "final", "captured_at": captured,
             "home_ml_close": -110, "draw_ml_close": 240, "away_ml_close": 300},
        ]}]}
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO matchiq_strikerapi_cache (cache_key,tool,params_json,payload_json,captured_at,credits_used,credits_remaining) VALUES (?,?,?,?,?,?,?)",
                     ("archive", "get_odds", '{"game_id":"g-archive"}', json.dumps(payload), captured, 5, 400))
    match = {"home_team":"A", "away_team":"B", "kickoff":"2099-11-01T20:00:00Z"}
    result = lookup_cached_bookmaker_odds(db, match, "g-archive")
    assert result["status"] == "fresh"
    assert result["bookmaker_count"] == 1
    assert result["books"][0]["bookmaker"] == "Archive Book"


def test_archive_without_snapshot_timestamp_is_not_treated_as_fresh(tmp_path):
    import json, sqlite3
    from datetime import datetime, timezone
    from backend.app.strikerapi_analysis import lookup_cached_bookmaker_odds

    db = tmp_path / "archive-without-timestamp.sqlite3"
    make_database(db, [])
    captured = datetime.now(timezone.utc).isoformat()
    payload = {"games": [{"game_id": "g-archive", "starts_at": "2099-11-01T20:00:00Z",
        "books": [{"provider": "Archive Book", "source": "archive",
                   "home_ml_open": 110, "draw_ml_open": 220, "away_ml_open": 250}]}]}
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO matchiq_strikerapi_cache (cache_key,tool,params_json,payload_json,captured_at,credits_used,credits_remaining) VALUES (?,?,?,?,?,?,?)",
                     ("archive", "get_odds", '{"game_id":"g-archive"}', json.dumps(payload), captured, 5, 400))
    match = {"home_team":"A", "away_team":"B", "kickoff":"2099-11-01T20:00:00Z"}
    result = lookup_cached_bookmaker_odds(db, match, "g-archive")
    assert result["status"] == "stale"
    assert result["bookmaker_count"] == 0


def test_fresh_get_odds_bookmaker_cache_marks_real_odds_connected(tmp_path):
    db = tmp_path / "status-get-odds.sqlite3"
    make_database(db, [])
    captured = datetime.now(timezone.utc).isoformat()
    payload = {"games": [{
        "game_id": "g-fresh", "starts_at": "2099-11-01T20:00:00Z", "status": "scheduled",
        "books": [{"provider": "Book A", "source": "daily", "captured_at": captured,
                   "home_ml_open": -110, "draw_ml_open": 240, "away_ml_open": 300}]
    }]}
    _insert_status_cache_row(db, "get_odds", payload, age_hours=0)
    state = cached_source_status(db)
    assert state["odds"]["connected"] is True
    assert state["odds"]["strikerapi_fresh"] is True


def test_bookmaker_odds_uses_cache_capture_time_when_book_timestamp_missing(tmp_path):
    import json, sqlite3
    from datetime import datetime, timezone
    from backend.app.strikerapi_analysis import lookup_cached_bookmaker_odds

    db = tmp_path / "bookmaker-cache-time.sqlite3"
    make_database(db, [])
    captured = datetime.now(timezone.utc).isoformat()
    payload = {"games": [{
        "game_id": "g-cache-time",
        "starts_at": "2099-11-01T20:00:00Z",
        "status": "scheduled",
        "books": [{"provider": "Book A", "source": "daily",
                   "home_ml_open": -110, "draw_ml_open": 240,
                   "away_ml_open": 300}]
    }]}
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO matchiq_strikerapi_cache "
            "(cache_key,tool,params_json,payload_json,captured_at,credits_used,credits_remaining) "
            "VALUES (?,?,?,?,?,?,?)",
            ("odds-cache-time", "get_odds", '{"game_id":"g-cache-time"}',
             json.dumps(payload), captured, 5, 480),
        )

    match = {"home_team": "A", "away_team": "B", "kickoff": "2099-11-01T20:00:00Z"}
    result = lookup_cached_bookmaker_odds(db, match, "g-cache-time")
    assert result["status"] == "fresh"
    assert result["books"][0]["captured_at"] == captured
    assert result["books"][0]["odds_decimal"] == {
        "home": 1.9091, "draw": 3.4, "away": 4.0,
    }


def test_source_health_uses_cache_capture_time_when_book_timestamp_missing(tmp_path):
    db = tmp_path / "health-cache-time.sqlite3"
    make_database(db, [])
    payload = {"games": [{
        "game_id": "g-health-time", "starts_at": "2099-11-01T20:00:00Z",
        "status": "scheduled",
        "books": [{"provider": "Book A", "source": "daily",
                   "home_ml_open": -110, "draw_ml_open": 240,
                   "away_ml_open": 300}]
    }]}
    _insert_status_cache_row(db, "get_odds", payload, age_hours=0)
    state = cached_source_status(db)
    assert state["odds"]["strikerapi_fresh"] is True
    assert state["odds"]["connected"] is True



def test_recent_archive_snapshot_marks_odds_connected_but_final_does_not(tmp_path):
    db = tmp_path / "health-archive.sqlite3"
    make_database(db, [])
    captured = datetime.now(timezone.utc).isoformat()
    payload = {"games": [{
        "game_id": "g-archive-health", "starts_at": "2099-11-01T20:00:00Z",
        "status": "scheduled",
        "books": [
            {"provider": "Archive Book", "source": "archive", "captured_at": captured,
             "home_ml_open": -110, "draw_ml_open": 240, "away_ml_open": 300},
            {"provider": "Final Book", "source": "final", "captured_at": captured,
             "home_ml_close": -105, "draw_ml_close": 245, "away_ml_close": 310},
        ]
    }]}
    _insert_status_cache_row(db, "get_odds", payload, age_hours=0)
    state = cached_source_status(db)
    assert state["odds"]["strikerapi_fresh"] is True
    assert state["odds"]["connected"] is True


def test_archive_without_snapshot_timestamp_does_not_mark_odds_connected(tmp_path):
    db = tmp_path / "health-archive-no-time.sqlite3"
    make_database(db, [])
    payload = {"games": [{
        "game_id": "g-archive-health", "starts_at": "2099-11-01T20:00:00Z",
        "status": "scheduled",
        "books": [{"provider": "Archive Book", "source": "archive",
                   "home_ml_open": -110, "draw_ml_open": 240, "away_ml_open": 300}]
    }]}
    _insert_status_cache_row(db, "get_odds", payload, age_hours=0)
    state = cached_source_status(db)
    assert state["odds"]["strikerapi_fresh"] is False
    assert state["odds"]["connected"] is False
