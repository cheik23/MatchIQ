from backend.app.recommendation_service import odds_competition_priority


def test_uefa_competitions_are_prioritized():
    assert odds_competition_priority("Europe · UEFA Champions League") == 0


def test_major_domestic_leagues_come_before_lower_divisions():
    assert odds_competition_priority("France · Ligue 1") < odds_competition_priority(
        "Czech-Republic · 4. liga - Divizie E"
    )


def test_unknown_competitions_remain_as_fallback():
    assert odds_competition_priority("Czech-Republic · 4. liga - Divizie E") == 3


def test_premier_league_cup_is_not_a_top_league():
    assert odds_competition_priority(
        "Angleterre · Premier League Cup"
    ) == 3


def test_ukrainian_premier_league_does_not_match_english_premier_league():
    assert odds_competition_priority(
        "Ukraine · Premier League"
    ) == 3


def test_top_french_and_german_leagues_keep_priority():
    assert odds_competition_priority("France · Ligue 1") == 1
    assert odds_competition_priority("Allemagne · Bundesliga") == 1


def test_second_german_division_has_lower_priority():
    assert odds_competition_priority(
        "Allemagne · 2. Bundesliga"
    ) == 2
