import sqlite3

from backend.app import player_knowledge_fpl as fpl


def test_normalize_name_removes_diacritics_and_punctuation():
    assert fpl._normalize_name("João Félix") == "joao felix"
    assert fpl._normalize_name("  Bukayo-Saka  ") == "bukayo saka"


def test_season_start_uses_football_season_boundary():
    assert fpl._season_start("2026-11-02T12:00:00Z") == 2026
    assert fpl._season_start("2026-03-15T12:00:00Z") == 2025


def test_current_season_year_prefers_current_event():
    events = [
        {"is_current": False, "deadline_time": "2025-08-01T12:00:00Z"},
        {"is_current": True, "deadline_time": "2026-11-02T12:00:00Z"},
    ]
    assert fpl._current_season_year(events) == 2026


def test_extract_metrics_uses_fpl_native_fields():
    metrics = fpl._extract_metrics({
        "total_points": 54,
        "minutes": 810,
        "goals_scored": 0,
        "assists": 2,
        "expected_goals": "1.25",
        "expected_assists": "0.70",
        "not_a_metric": 100,
    })
    assert metrics["total_points"] == 54
    assert metrics["goals_scored"] == 0
    assert metrics["expected_goals"] == 1.25
    assert metrics["expected_assists"] == 0.7
    assert "not_a_metric" not in metrics


def test_season_label():
    assert fpl._season_label(2026) == "2026/27"


def test_request_model_has_safe_history_cap():
    body = fpl.FPLSyncRequest()
    assert body.max_player_histories == 18
    try:
        fpl.FPLSyncRequest(max_player_histories=19)
    except Exception:
        pass
    else:
        raise AssertionError("max_player_histories must not exceed 18")


def test_zero_history_limit_selects_nothing():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE player_sync_state "
        "(source TEXT, job_key TEXT, last_status TEXT)"
    )

    pending = [(10, "fpl:10", {"minutes": 90})]

    assert fpl._select_history_candidates(conn, pending, 0, False) == []
    conn.close()


def test_history_selection_respects_limit_and_completed_state():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE player_sync_state "
        "(source TEXT, job_key TEXT, last_status TEXT)"
    )
    conn.execute(
        "INSERT INTO player_sync_state VALUES ('fpl', 'history:10', 'success')"
    )

    pending = [
        (10, "fpl:10", {"minutes": 90}),
        (20, "fpl:20", {"minutes": 90}),
        (30, "fpl:30", {"minutes": 90}),
    ]

    selected = fpl._select_history_candidates(conn, pending, 1, False)
    assert selected == [pending[1]]

    forced = fpl._select_history_candidates(conn, pending, 1, True)
    assert forced == [pending[0]]

    conn.close()


def test_fpl_sync_finalization_uses_shared_run_columns():
    import inspect

    source = inspect.getsource(fpl.sync_fpl_players)
    assert "players_saved=?" not in source
    assert "players_seen=?" in source
    assert "match_stats_fetched=?" in source
