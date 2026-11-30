from datetime import date, timedelta

import pytest

from backend.app.prediction_engine import (
    InsufficientHistoryError,
    _competition_family,
    build_pre_match_prediction,
)


def test_hungarian_nb_divisions_are_separate():
    assert _competition_family("Hongrie · NB I") == "hungary nb i"
    assert _competition_family("Hungary · NB I") == "hungary nb i"
    assert _competition_family("Hungary · NB II") == "hungary nb ii"
    assert _competition_family("Hungary · NB III - Northeast") == (
        "hungary nb iii northeast"
    )
    assert _competition_family("Hungary · NB III - Northwest") == (
        "hungary nb iii northwest"
    )

    assert _competition_family("Hungary · NB I") != (
        _competition_family("Hungary · NB II")
    )
    assert _competition_family("Hungary · NB II") != (
        _competition_family("Hungary · NB III - Northeast")
    )
    assert _competition_family("Hungary · NB III - Northeast") != (
        _competition_family("Hungary · NB III - Northwest")
    )


def test_greek_super_league_divisions_are_separate():
    assert _competition_family("Greece · Super League 1") == (
        "greece super league 1"
    )
    assert _competition_family("Grèce · Super League 1") == (
        "greece super league 1"
    )
    assert _competition_family("Greece · Super League 2") == (
        "greece super league 2"
    )
    assert _competition_family("Grèce · Super League") == (
        "greece super league"
    )

    assert _competition_family("Greece · Super League 1") != (
        _competition_family("Greece · Super League 2")
    )


@pytest.mark.parametrize(
    "target_competition,other_competition",
    [
        ("Hungary · NB I", "Hungary · NB II"),
        ("Hungary · NB I", "Hungary · NB III - Northeast"),
        ("Greece · Super League 1", "Greece · Super League 2"),
    ],
)
def test_prediction_refuses_history_from_another_division(
    target_competition, other_competition
):
    history = []

    for index in range(20):
        day = date(2026, 10, 1) + timedelta(days=index)
        history.append({
            "id": f"foreign-division-{index}",
            "competition": other_competition,
            "home_team": f"Historical Home {index}",
            "away_team": f"Historical Away {index}",
            "kickoff": f"{day.isoformat()}T15:00:00+00:00",
            "home_score": 1,
            "away_score": 0,
            "data_source": "test",
        })

    target = {
        "id": "target-match",
        "competition": target_competition,
        "home_team": "Target Home",
        "away_team": "Target Away",
        "kickoff": "2026-11-01T18:00:00+00:00",
        "home_score": None,
        "away_score": None,
        "data_source": "test",
    }

    with pytest.raises(InsufficientHistoryError, match="Historique compatible insuffisant"):
        build_pre_match_prediction(target, history)
