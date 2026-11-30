from datetime import datetime, timedelta, timezone

from backend.app.match_analysis_service import _dedupe_history, build_match_analysis

NOW = datetime(2026, 10, 27, 20, 0, tzinfo=timezone.utc)
MATCH = {
    "id": "test-1", "competition": "France · Ligue 1",
    "kickoff": "2026-10-28T20:00:00+00:00",
    "home_team": "Paris FC", "away_team": "Lyon",
}


def histories():
    rows = []
    for i, (home, away, hs, aws) in enumerate([
        ("Paris FC", "Lyon", 1, 0),
        ("Rennes", "Paris FC", 1, 1),
        ("Paris FC", "Nice", 2, 1),
        ("Lyon", "Lille", 0, 2),
        ("Marseille", "Lyon", 1, 1),
        ("Paris FC", "Nantes", 0, 1),
    ]):
        rows.append({
            "id": f"hist-{i}", "competition": "France · Ligue 1",
            "kickoff": (NOW - timedelta(days=i + 1)).isoformat(),
            "home_team": home, "away_team": away,
            "home_score": hs, "away_score": aws,
        })
    return rows


def prediction_builder(match, history):
    assert all(r["kickoff"] < match["kickoff"] for r in history)
    return {"probabilities": {"home_win_probability": 0.5, "draw_probability": 0.3, "away_win_probability": 0.2},
            "expected_home_goals": 1.4, "expected_away_goals": 0.8}


def test_report_contains_recent_form_and_model_probabilities():
    report = build_match_analysis(MATCH, histories(), prediction_builder=prediction_builder, now=NOW)
    assert report["model"]["status"] == "ok"
    assert report["model"]["probabilities_1x2"] == {"home": 0.5, "draw": 0.3, "away": 0.2}
    assert report["recent_form"]["home"]["sample_size"] > 0
    assert report["recent_form"]["away"]["sample_size"] > 0
    assert report["model"]["calibrated"] is False


def test_report_never_calls_a_bet_without_fresh_odds():
    report = build_match_analysis(MATCH, histories(), prediction_builder=prediction_builder, now=NOW)
    assert report["value_status"] == "no_fresh_odds"
    assert "aucune cote fraîche" in report["verdict"].lower()


def test_fresh_odds_can_create_only_unvalidated_potential_value():
    odds = {
        "match_id": "test-1", "fixture_id": "1", "status": "ok",
        "captured_at": NOW.isoformat(),
        "odds_json": '{"home":{"odd":2.2,"bookmaker":"TestBook"},"draw":{"odd":3.1},"away":{"odd":4.0}}',
    }
    report = build_match_analysis(MATCH, histories(), odds, prediction_builder=prediction_builder, now=NOW)
    assert report["value_status"] == "model_uncalibrated_no_value_call"
    assert report["model_calibration_validated"] is False
    assert report["value_bet_permitted"] is False
    assert report["best_estimated_outcome"] is None
    assert report["best_estimated_return_percent"] is None
    assert report["exploratory_best_estimated_outcome"] == "home"
    assert report["exploratory_expected_return_percent"] >= 3


def test_historical_rows_after_kickoff_are_excluded():
    rows = histories() + [{
        "id": "future", "competition": "France · Ligue 1",
        "kickoff": "2026-10-29T12:00:00+00:00", "home_team": "Paris FC",
        "away_team": "Lyon", "home_score": 9, "away_score": 0,
    }]
    report = build_match_analysis(MATCH, rows, prediction_builder=prediction_builder, now=NOW)
    assert report["historical_basis"]["deduplicated_results_before_kickoff"] == len(histories())


def test_missing_prediction_is_reported_without_fabricating_probabilities():
    def fail(match, history):
        raise RuntimeError("do not leak this detail")
    report = build_match_analysis(MATCH, histories(), prediction_builder=fail, now=NOW)
    assert report["model"]["status"] == "error"
    assert report["model"]["probabilities_1x2"] is None
    assert "do not leak" not in str(report)


def test_analyst_dedupes_ligue1_aliases_across_sources():
    rows = [
        {
            "competition": "France Ligue 1 2023/2024",
            "kickoff": "2023-08-13T12:00:00+00:00",
            "home_team": "Brest",
            "away_team": "Lens",
            "home_score": 3,
            "away_score": 2,
            "data_source": "football-data.co.uk",
        },
        {
            "competition": "France · Ligue 1",
            "kickoff": "2023-08-13T11:00:00+00:00",
            "home_team": "Stade Brestois 29",
            "away_team": "Racing Club de Lens",
            "home_score": 3,
            "away_score": 2,
            "data_source": "openfootball",
        },
    ]

    kickoff = datetime(2026, 10, 29, tzinfo=timezone.utc)
    result = _dedupe_history(rows, kickoff)

    assert len(result) == 1
    assert result[0]["data_source"] == "openfootball"
