from backend.app.prediction_engine import _dedupe_historical_rows


def test_french_league_aliases_are_not_applied_to_other_competitions():
    first = {
        "competition": "UEFA Champions League",
        "home_team": "Paris Saint-Germain FC",
        "away_team": "Olympique de Marseille",
        "kickoff": "2024-10-19T18:00:00+00:00",
        "home_score": 3,
        "away_score": 0,
        "data_source": "source-a",
    }
    second = {
        **first,
        "home_team": "Paris SG",
        "away_team": "Marseille",
        "data_source": "source-b",
    }
    assert len(_dedupe_historical_rows([first, second])) == 2
