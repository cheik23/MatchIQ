from backend.app.recommendation_service import is_european_odds_competition


def test_european_odds_filter_rejects_asian_international_competitions():
    assert not is_european_odds_competition(
        "International · AFC Champions League Elite"
    )


def test_european_odds_filter_accepts_uefa_competitions():
    assert is_european_odds_competition(
        "International · UEFA Champions League"
    )


def test_european_odds_filter_keeps_european_domestic_competitions():
    assert is_european_odds_competition(
        "Czech-Republic · 4. liga - Divizie E"
    )


def test_european_odds_filter_rejects_unclassified_international_events():
    assert not is_european_odds_competition("International · Friendlies")

def test_qatar_afc_champions_league_is_not_european_odds_eligible():
    assert not is_european_odds_competition(
        "Qatar · AFC Champions League"
    )

def test_premier_league_cup_is_not_a_senior_competition():
    from backend.app.recommendation_service import is_senior_competition

    assert not is_senior_competition(
        "Angleterre · Premier League Cup"
    )
