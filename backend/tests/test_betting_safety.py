import json
import sqlite3
from datetime import datetime, timedelta, timezone

from backend.app.betting_safety import (
    enrich_report_with_api_football_odds,
    read_cached_api_football_odds,
)


def _database(tmp_path, now, status="ok", odds=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "matchiq.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE matchiq_odds_cache (
        fixture_id TEXT PRIMARY KEY, match_id TEXT NOT NULL, odds_json TEXT NOT NULL,
        captured_at TEXT NOT NULL, raw_events INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'ok')""")
    if odds is None:
        odds = {
            "home": {"odd": 2.2, "bookmaker": "Book A", "market": "Match Winner"},
            "draw": {"odd": 3.1, "bookmaker": "Book B", "market": "Match Winner"},
            "away": {"odd": 4.0, "bookmaker": "Book C", "market": "Match Winner"},
        }
    conn.execute("INSERT INTO matchiq_odds_cache VALUES(?,?,?,?,1,?)", (
        "123", "espn-test", json.dumps(odds), (now - timedelta(minutes=5)).isoformat(), status
    ))
    conn.commit()
    conn.close()
    return path


def _match(now):
    return {
        "id": "espn-test", "competition": "France · Ligue 1",
        "home_team": "Lyon", "away_team": "Lille",
        "kickoff": (now + timedelta(hours=3)).isoformat(),
        "home_score": None, "away_score": None,
    }


def test_fresh_api_football_odds_are_read_from_local_cache(tmp_path):
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    path = _database(tmp_path, now)
    result = read_cached_api_football_odds(path, _match(now), now=now)
    assert result["status"] == "fresh"
    assert result["fresh"] is True
    assert result["odds"]["home"]["odd"] == 2.2


def test_stale_or_no_odds_cache_is_not_treated_as_current(tmp_path):
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    path = _database(tmp_path, now - timedelta(hours=8))
    result = read_cached_api_football_odds(path, _match(now), now=now)
    assert result["status"] == "stale"
    assert result["fresh"] is False

    no_odds = _database(tmp_path / "empty", now, status="no_odds", odds={})
    result = read_cached_api_football_odds(no_odds, _match(now), now=now)
    assert result["status"] == "no_odds"
    assert result["fresh"] is False


def test_analyst_report_gets_api_odds_but_blocks_unvalidated_value(tmp_path):
    now = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
    match = _match(now)
    path = _database(tmp_path, now)
    auto = {
        "model": {"status": "baseline_non_calibree", "calibrated": False,
                  "historical_results_used": 100},
        "historical_results_used": 100,
        "market_probabilities": {"home_win": 0.55, "draw": 0.25, "away_win": 0.20},
        "markets": [{"market": "home_win"}, {"market": "draw"}, {"market": "away_win"}],
        "betting_assessment": {"status": "odds_missing"},
    }
    report = {
        "match": match, "pre_match_analysis": auto, "markets": [],
        "limitations": ["Aucune cote bookmaker réelle et récente n'est connectée."],
        "report_text": "Aucune cote bookmaker réelle et récente n'est connectée.",
    }
    result = enrich_report_with_api_football_odds(report, match, path, now=now)
    assert result["api_football_odds"]["status"] == "fresh"
    assert result["real_odds_source"] == "API-Football"
    assessment = result["pre_match_analysis"]["betting_assessment"]
    assert assessment["action"] == "NO_VALUE_BET_RECOMMENDATION"
    assert assessment["value_bet_permitted"] is False
    assert auto["markets"][0]["real_odds"] == 2.2
