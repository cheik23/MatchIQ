import pytest

from backend.app.prediction_engine import (
    InsufficientHistoryError,
    _historical_row_precedes_target,
    build_pre_match_prediction,
)
from backend.app.main import _matchiq_build_recent_team_context
from backend.app.match_analysis_service import _dedupe_history


TARGET = "2026-10-31T18:00:00+00:00"


def test_date_only_result_same_day_is_excluded():
    assert not _historical_row_precedes_target(
        "2026-10-31", TARGET
    )


def test_date_only_result_previous_utc_day_is_eligible():
    assert _historical_row_precedes_target(
        "2026-10-30", TARGET
    )


def test_date_only_result_future_day_is_excluded():
    assert not _historical_row_precedes_target(
        "2026-11-01", TARGET
    )


def test_precise_timestamp_before_target_same_day_is_eligible():
    assert _historical_row_precedes_target(
        "2026-10-31T17:59:59+00:00", TARGET
    )


def test_precise_timestamp_after_target_is_excluded():
    assert not _historical_row_precedes_target(
        "2026-10-31T18:00:01+00:00", TARGET
    )


def test_offset_timestamp_is_compared_in_utc():
    assert _historical_row_precedes_target(
        "2026-10-31T19:00:00+02:00", TARGET
    )


def test_invalid_or_missing_date_is_not_accepted():
    assert not _historical_row_precedes_target(None, TARGET)
    assert not _historical_row_precedes_target("date inconnue", TARGET)
    assert not _historical_row_precedes_target("2026-10-30", None)


def test_prediction_excludes_same_day_date_only_history():
    match = {
        "competition": "France · Ligue 1",
        "kickoff": TARGET,
        "home_team": "Team Target",
        "away_team": "Opponent Target",
        "home_score": None,
        "away_score": None,
    }

    rows = []
    for i in range(20):
        rows.append({
            "id": f"date-only-{i}",
            "competition": "France · Ligue 1",
            "kickoff": "2026-10-31",
            "home_team": f"Team {i}",
            "away_team": f"Opponent {i}",
            "home_score": 2,
            "away_score": 0,
            "data_source": "test",
        })

    with pytest.raises(
        InsufficientHistoryError,
        match="Historique compatible insuffisant",
    ):
        build_pre_match_prediction(match, rows)


def test_recent_team_context_excludes_same_day_date_only_rows():
    match = {
        "competition": "England · Premier League",
        "kickoff": TARGET,
        "home_team": "Arsenal",
        "away_team": "Chelsea",
    }

    rows = [
        {
            "id": "same-day",
            "competition": "England · Premier League",
            "kickoff": "2026-10-31",
            "home_team": "Arsenal",
            "away_team": "Opponent A",
            "home_score": 3,
            "away_score": 0,
            "data_source": "test",
        },
        {
            "id": "previous-day",
            "competition": "England · Premier League",
            "kickoff": "2026-10-30",
            "home_team": "Chelsea",
            "away_team": "Opponent B",
            "home_score": 1,
            "away_score": 0,
            "data_source": "test",
        },
    ]

    context = _matchiq_build_recent_team_context(match, rows)

    assert context["teams"]["home"]["matches_used"] == 0
    assert context["teams"]["away"]["matches_used"] == 1
    assert context["teams"]["away"]["recent_matches"][0]["date"][:10] == "2026-10-30"


def test_match_analysis_service_excludes_same_day_date_only_rows():
    rows = [
        {
            "id": "same-day",
            "competition": "France · Ligue 1",
            "kickoff": "2026-10-31",
            "home_team": "Team A",
            "away_team": "Team B",
            "home_score": 1,
            "away_score": 0,
        },
        {
            "id": "previous-day",
            "competition": "France · Ligue 1",
            "kickoff": "2026-10-30",
            "home_team": "Team C",
            "away_team": "Team D",
            "home_score": 2,
            "away_score": 0,
        },
    ]

    result = _dedupe_history(rows, __import__("datetime").datetime.fromisoformat(TARGET))

    assert len(result) == 1
    assert result[0]["id"] == "previous-day"
