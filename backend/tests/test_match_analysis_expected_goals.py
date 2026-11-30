from backend.app.match_analysis_service import _model_summary


def test_extract_expected_goals_from_poisson_engine_output():
    raw = {
        "model": {
            "expected_goals_home": 1.874,
            "expected_goals_away": 3.032,
        },
        "market_probabilities": {
            "home_win": 0.222361,
            "draw": 0.163950,
            "away_win": 0.613689,
        },
    }

    result = _model_summary(raw)
    assert result["expected_goals"] == {"home": 1.87, "away": 3.03}
    assert result["probabilities_1x2"] == {
        "home": 0.222361,
        "draw": 0.16395,
        "away": 0.613689,
    }
