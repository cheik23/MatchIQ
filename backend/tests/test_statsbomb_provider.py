import pytest

from backend.app.statsbomb_provider import (
    StatsBombProviderError,
    analyze_events,
    fetch_matches,
)


def test_analyze_events_calculates_shots_xg_and_passes():
    events = [
        {
            "id": "e1",
            "type": {"name": "Pass"},
            "team": {"id": 1, "name": "Alpha FC"},
            "player": {"id": 11, "name": "Player A"},
            "location": [20, 40],
            "pass": {"end_location": [35, 40]},
            "possession": 1,
            "possession_team": {"id": 1, "name": "Alpha FC"},
        },
        {
            "id": "e2",
            "type": {"name": "Shot"},
            "team": {"id": 1, "name": "Alpha FC"},
            "player": {"id": 11, "name": "Player A"},
            "location": [110, 38],
            "shot": {
                "statsbomb_xg": 0.25,
                "outcome": {"name": "Goal"},
                "body_part": {"name": "Right Foot"},
                "technique": {"name": "Normal"},
            },
            "possession": 1,
            "possession_team": {"id": 1, "name": "Alpha FC"},
            "minute": 12,
            "second": 5,
            "period": 1,
        },
        {
            "id": "e3",
            "type": {"name": "Shot"},
            "team": {"id": 2, "name": "Beta FC"},
            "player": {"id": 21, "name": "Player B"},
            "location": [100, 25],
            "shot": {
                "statsbomb_xg": 0.10,
                "outcome": {"name": "Off T"},
            },
            "possession": 2,
            "possession_team": {"id": 2, "name": "Beta FC"},
            "minute": 17,
            "second": 2,
            "period": 1,
        },
    ]

    lineups = [
        {
            "team_id": 1,
            "team_name": "Alpha FC",
            "lineup": [
                {
                    "player_id": 11,
                    "player_name": "Player A",
                    "positions": [{"position": "Centre Forward"}],
                }
            ],
        }
    ]

    result = analyze_events(123, events, lineups)
    alpha = next(team for team in result["teams"] if team["team_name"] == "Alpha FC")
    player = next(player for player in result["players"] if player["player_name"] == "Player A")

    assert result["match_id"] == 123
    assert result["event_count"] == 3
    assert len(result["shots"]) == 2
    assert alpha["shots"] == 1
    assert alpha["goals_from_shot_events"] == 1
    assert alpha["xg"] == 0.25
    assert alpha["passes_attempted"] == 1
    assert alpha["passes_completed"] == 1
    assert player["shots"] == 1
    assert player["positions"] == ["Centre Forward"]
    assert result["lineups_available"] is True


def test_invalid_competition_id_is_rejected_before_network_access():
    with pytest.raises(StatsBombProviderError):
        fetch_matches("../../invalid", 1)


def test_missing_xg_is_reported_as_unavailable_not_zero():
    result = analyze_events(
        124,
        [{
            "type": {"name": "Shot"},
            "team": {"id": 1, "name": "Alpha FC"},
            "player": {"id": 11, "name": "Player A"},
            "shot": {"outcome": {"name": "Saved"}},
        }],
    )

    assert result["teams"][0]["xg"] is None
    assert result["teams"][0]["xg_shots_with_value"] == 0
