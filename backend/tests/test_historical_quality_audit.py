from datetime import date

from backend.app.historical_quality_audit import audit_historical_rows


def fixture(**changes):
    row = {
        "competition": "France · Ligue 1",
        "home_team": "Paris-Saint-Germain FC",
        "away_team": "Olympique de Marseille",
        "kickoff": "2024-10-19T18:00:00+00:00",
        "home_score": 3,
        "away_score": 0,
        "data_source": "openfootball",
    }
    row.update(changes)
    return row


def test_alias_aware_duplicate_group_is_counted_once():
    a = fixture()
    b = fixture(
        competition="France Ligue 1 2024/2025",
        home_team="Paris SG",
        away_team="Marseille",
        data_source="football-data.co.uk",
    )
    result = audit_historical_rows([a, b], today=date(2026, 10, 28))
    assert result["raw_scored_rows"] == 2
    assert result["duplicate_groups"] == 1
    assert result["extra_duplicate_rows"] == 1
    assert result["inter_source_duplicate_groups"] == 1
    assert result["estimated_unique_matches"] == 1
    assert result["per_family"]["france ligue 1"]["normalized_teams"] == 2


def test_same_match_with_conflicting_scores_is_reported_not_merged():
    a = fixture()
    b = fixture(home_score=2, data_source="football-data.co.uk")
    result = audit_historical_rows([a, b], today=date(2026, 10, 28))
    assert result["duplicate_groups"] == 0
    assert result["conflicting_score_groups"] == 1
    assert result["estimated_unique_matches"] == 2


def test_different_dates_are_not_duplicates():
    result = audit_historical_rows([
        fixture(),
        fixture(kickoff="2024-10-20T18:00:00+00:00", data_source="football-data.co.uk"),
    ], today=date(2026, 10, 28))
    assert result["duplicate_groups"] == 0
    assert result["estimated_unique_matches"] == 2


def test_league_specific_aliases_do_not_cross_competitions():
    a = fixture(competition="UEFA Champions League")
    b = fixture(
        competition="UEFA Champions League",
        home_team="Paris SG",
        away_team="Marseille",
        data_source="another-source",
    )
    # The names happen to normalize similarly, but French Ligue 1-specific
    # aliases are not globally applied to other competition families.
    result = audit_historical_rows([a, b], today=date(2026, 10, 28))
    assert result["duplicate_groups"] == 0
    assert result["estimated_unique_matches"] == 2


def test_rows_with_future_kickoff_are_excluded_from_audit_counts():
    result = audit_historical_rows([
        fixture(kickoff="2027-01-01T12:00:00+00:00")
    ], today=date(2026, 10, 28))
    assert result["future_scored_rows_excluded"] == 1
    assert result["eligible_rows"] == 0
