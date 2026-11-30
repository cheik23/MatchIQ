from backend.app.prediction_engine import _dedupe_historical_rows


def fixture(**changes):
    row = {
        "competition": "France · Ligue 1",
        "home_team": "Paris Saint-Germain FC",
        "away_team": "Olympique de Marseille",
        "kickoff": "2024-10-19T18:00:00+00:00",
        "home_score": 3,
        "away_score": 0,
        "data_source": "openfootball",
    }
    row.update(changes)
    return row


def test_duplicate_aliases_from_two_sources_count_once():
    openfootball = fixture()
    football_data = fixture(
        competition="France Ligue 1 2024/2025",
        home_team="Paris SG",
        away_team="Marseille",
        data_source="football-data.co.uk",
    )

    result = _dedupe_historical_rows([football_data, openfootball])

    assert len(result) == 1
    assert result[0]["data_source"] == "openfootball"


def test_conflicting_scores_are_excluded_from_model_history():
    first = fixture()
    second = fixture(home_score=2)

    result, conflicts = _dedupe_historical_rows(
        [first, second], return_conflicts=True
    )

    assert result == []
    assert conflicts["conflicting_score_groups"] == 1
    assert conflicts["conflicting_rows_excluded"] == 2


def test_different_dates_are_not_merged():
    first = fixture()
    second = fixture(kickoff="2024-10-20T18:00:00+00:00")

    assert len(_dedupe_historical_rows([first, second])) == 2


def test_different_competitions_are_not_merged():
    first = fixture()
    second = fixture(
        competition="Espagne · La Liga",
        home_team="Paris Saint-Germain FC",
        away_team="Olympique de Marseille",
    )

    assert len(_dedupe_historical_rows([first, second])) == 2


def test_incomplete_results_are_preserved():
    first = fixture(home_score=None, away_score=None)
    second = fixture(home_score=None, away_score=None)

    assert len(_dedupe_historical_rows([first, second])) == 2


def test_home_and_away_order_is_preserved():
    first = fixture()
    second = fixture(
        home_team="Olympique de Marseille",
        away_team="Paris Saint-Germain FC",
        home_score=0,
        away_score=3,
    )

    assert len(_dedupe_historical_rows([first, second])) == 2


def test_prediction_excludes_all_rows_of_a_conflicting_match():
    from datetime import datetime, timedelta, timezone
    from backend.app.prediction_engine import build_pre_match_prediction

    history = []
    start = datetime(2025, 1, 2, 15, tzinfo=timezone.utc)

    for index in range(12):
        kickoff = (start + timedelta(days=index * 2)).isoformat()
        history.append({
            "competition": "France · Ligue 1",
            "home_team": "Paris Saint-Germain FC",
            "away_team": f"Opponent Home {index}",
            "kickoff": kickoff,
            "home_score": 2,
            "away_score": 0,
            "data_source": "openfootball",
        })

    for index in range(12):
        kickoff = (start + timedelta(days=index * 2 + 1)).isoformat()
        history.append({
            "competition": "France · Ligue 1",
            "home_team": f"Opponent Away {index}",
            "away_team": "Olympique de Marseille",
            "kickoff": kickoff,
            "home_score": 0,
            "away_score": 1,
            "data_source": "football-data.org",
        })

    conflict_date = "2025-01-01T15:00:00+00:00"
    history.extend([
        {
            "competition": "France · Ligue 1",
            "home_team": "Paris Saint-Germain FC",
            "away_team": "Olympique de Marseille",
            "kickoff": conflict_date,
            "home_score": 2,
            "away_score": 0,
            "data_source": "openfootball",
        },
        {
            "competition": "France · Ligue 1",
            "home_team": "PSG",
            "away_team": "Marseille",
            "kickoff": conflict_date,
            "home_score": 1,
            "away_score": 0,
            "data_source": "football-data.org",
        },
    ])

    target = {
        "id": "conflict-integration-target",
        "competition": "France · Ligue 1",
        "home_team": "PSG",
        "away_team": "Marseille",
        "kickoff": "2025-02-01T15:00:00+00:00",
        "home_score": None,
        "away_score": None,
    }

    prediction = build_pre_match_prediction(target, history)
    model = prediction["model"]

    assert model["historical_results_used"] == 24
    assert model["conflicting_score_groups_excluded"] == 1
    assert model["conflicting_historical_rows_excluded"] == 2
    assert model["historical_rows_received"] == 26
