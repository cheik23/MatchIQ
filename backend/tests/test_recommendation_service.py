from backend.app.recommendation_service import (
    dedupe_historical_rows, dedupe_upcoming_matches, evaluate_prediction,
    is_european_competition, is_senior_competition, normalize_team,
)


def test_team_alias_normalization_handles_common_variants():
    assert normalize_team("Paris Saint-Germain FC") == normalize_team("Paris SG")
    assert normalize_team("Stade Brestois 29") == normalize_team("Brest")
    assert normalize_team("AS Saint-Étienne") == normalize_team("St Etienne")


def test_european_competition_filter_includes_european_and_excludes_other_regions():
    assert is_european_competition("Europe · Premier League")
    assert is_european_competition("Italie · Serie A")
    assert is_european_competition("International · UEFA Champions League")
    assert not is_european_competition("Amérique du Nord · MLS")
    assert not is_european_competition("Asie · J.League")


def test_senior_filter_distinguishes_youth_and_women():
    assert is_senior_competition("France · Ligue 1")
    assert not is_senior_competition("International · UEFA Youth League")
    assert not is_senior_competition("Frauen Fußballbundesliga")


def test_upcoming_dedupe_keeps_higher_priority_source():
    rows = [
        {"id":"espn:1","competition":"Europe · Premier League","home_team":"Man Utd","away_team":"Chelsea","kickoff":"2026-11-01T16:00:00+00:00","data_source":"espn"},
        {"id":"api-football:2","competition":"Angleterre · Premier League","home_team":"Manchester United","away_team":"Chelsea FC","kickoff":"2026-11-01T16:05:00+00:00","data_source":"api_football"},
    ]
    kept, duplicates = dedupe_upcoming_matches(rows)
    assert len(kept) == 1 and duplicates == 1
    assert kept[0]["id"] == "api-football:2"


def test_history_dedupe_only_drops_exact_same_score_duplicates():
    base = {"competition":"France · Ligue 1", "home_team":"Lyon", "away_team":"Ajaccio", "kickoff":"2023-08-01T18:00:00+00:00", "home_score":2, "away_score":0, "data_source":"openfootball"}
    duplicate = {**base, "id":"old", "competition":"France Ligue 1 2023/2024", "home_team":"Olympique Lyonnais", "data_source":"football-data.co.uk"}
    conflict = {**base, "id":"conflict", "home_score":1, "data_source":"openligadb"}
    kept, duplicates = dedupe_historical_rows([duplicate, base, conflict])
    assert duplicates == 1
    assert len(kept) == 2


def test_prediction_without_odds_is_never_called_value_bet():
    result = evaluate_prediction(
        {"id":"x","competition":"France · Ligue 1","kickoff":"2026-11-01T18:00:00Z","home_team":"Lyon","away_team":"Lille"},
        {"market_probabilities":{"home_win":0.55,"draw":0.25,"away_win":0.20},"historical_results_used":45,"home_team_form":{"form":"WWD"}},
        None,
    )
    assert result["status"] == "prediction_without_odds"
    assert result["real_odds_available"] is False
    assert result["expected_return_percent"] is None



def test_fresh_odds_never_create_value_without_validated_calibration():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    match = {
        "id": "test-match", "competition": "France · Ligue 1",
        "kickoff": (now + timedelta(hours=4)).isoformat(),
        "home_team": "Lyon", "away_team": "Lille",
    }
    prediction = {
        "market_probabilities": {"home_win": 0.55, "draw": 0.25, "away_win": 0.20},
        "historical_results_used": 100,
        "model": {"status": "baseline_non_calibree", "calibrated": False,
                      "historical_results_used": 100},
    }
    odds = {
        "status": "ok", "source": "API-Football", "captured_at": now.isoformat(),
        "odds": {
            "home": {"odd": 2.2, "bookmaker": "Book A"},
            "draw": {"odd": 3.1, "bookmaker": "Book B"},
            "away": {"odd": 4.0, "bookmaker": "Book C"},
        },
    }
    result = evaluate_prediction(match, prediction, odds)
    assert result["real_odds_available"] is True
    assert result["status"] == "model_uncalibrated_no_value_call"
    assert result["value_bet_permitted"] is False
    assert result["expected_return_percent"] is None
    assert result["exploratory_expected_return_percent"] >= 3


def test_calibration_gate_rejects_in_sample_or_incomplete_metadata():
    from backend.app.recommendation_service import has_validated_calibration

    valid = {
        "model_calibrated": True,
        "model": {"calibrated": True},
        "calibration": {
            "status": "validated", "evaluation_method": "chronological_out_of_sample",
            "out_of_sample": True, "trained_before_evaluation": True,
            "evaluation_sample_size": 800, "log_loss_improved": True,
            "brier_improved": True,
        },
    }
    assert has_validated_calibration(valid) is True
    valid["calibration"]["out_of_sample"] = False
    assert has_validated_calibration(valid) is False


def test_odds_with_future_timestamp_are_rejected():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    match = {
        "id": "test-match", "competition": "France · Ligue 1",
        "kickoff": (now + timedelta(hours=4)).isoformat(),
        "home_team": "Lyon", "away_team": "Lille",
    }
    prediction = {
        "market_probabilities": {"home_win": 0.55, "draw": 0.25, "away_win": 0.20},
        "historical_results_used": 100,
        "model": {"status": "baseline_non_calibree", "calibrated": False},
    }
    odds = {
        "status": "ok", "captured_at": (now + timedelta(minutes=5)).isoformat(),
        "odds": {"home": {"odd": 2.2}, "draw": {"odd": 3.1}, "away": {"odd": 4.0}},
    }
    result = evaluate_prediction(match, prediction, odds)
    assert result["real_odds_available"] is False
    assert result["value_bet_permitted"] is False


def test_odds_refresh_candidates_are_ranked_by_competition_priority():
    from backend.app.recommendation_service import (
        odds_competition_priority,
        parse_datetime,
        sort_odds_refresh_candidates,
    )

    candidates = [
        {"id": "later", "competition": "Europe · Premier League", "kickoff": "2026-11-02T20:00:00Z"},
        {"id": "cup", "competition": "Portugal · Taça da Liga", "kickoff": "2026-10-30T18:00:00Z"},
        {"id": "earlier", "competition": "Europe · Premier League", "kickoff": "2026-11-01T18:00:00Z"},
    ]
    original = list(candidates)

    ordered = sort_odds_refresh_candidates(candidates)
    expected = sorted(
        original,
        key=lambda row: (
            odds_competition_priority(row.get("competition")),
            parse_datetime(row.get("kickoff")),
            str(row.get("competition") or "").casefold(),
            str(row.get("id") or ""),
        ),
    )

    assert [row["id"] for row in ordered] == [row["id"] for row in expected]
    assert candidates == original  # sorting is non-mutating
