import pytest

from backend.app.prediction_engine import _competition_family
from backend.app.recommendation_service import (
    competition_family as recommendation_competition_family,
    is_european_competition,
    is_senior_competition,
)


def test_african_ligue_one_does_not_borrow_french_history():
    france = _competition_family("France · Ligue 1")

    for country in (
        "Algeria",
        "Tunisia",
        "Burkina Faso",
        "Congo DR",
        "Ivory Coast",
    ):
        assert _competition_family(f"{country} · Ligue 1") != france


def test_guatemala_liga_nacional_is_not_spanish_la_liga():
    guatemala = _competition_family("Guatemala · Liga Nacional")
    spain = _competition_family("Spain · La Liga")

    assert guatemala != spain


def test_afc_champions_league_is_separate_from_uefa():
    elite = _competition_family(
        "International · AFC Champions League Elite"
    )
    two = _competition_family(
        "International · AFC Champions League Two"
    )
    uefa = _competition_family("UEFA Champions League")

    assert elite == "afc champions league elite"
    assert two == "afc champions league two"
    assert len({elite, two, uefa}) == 3


def test_other_continental_champions_leagues_are_isolated():
    agcff = _competition_family(
        "International · AGCFF Gulf Champions League"
    )
    caf = _competition_family("CAF Champions League")
    uefa = _competition_family("UEFA Champions League")

    assert agcff == "agcff gulf champions league"
    assert caf == "caf champions league"
    assert len({agcff, caf, uefa}) == 3


def test_womens_and_youth_competitions_are_separate():
    mens = _competition_family("Germany · Bundesliga")
    womens = _competition_family("Germany · Frauen Bundesliga")
    youth = _competition_family("Germany · U19 Bundesliga")

    assert womens == "germany women bundesliga"
    assert len({mens, womens, youth}) == 3


def test_uefa_womens_champions_league_is_separate():
    womens = _competition_family(
        "International · UEFA Champions League Women"
    )
    mens = _competition_family("UEFA Champions League")

    assert womens == "uefa champions league women"
    assert womens != mens


def test_german_and_austrian_divisions_remain_separate():
    germany = _competition_family("Germany · Bundesliga")
    austria = _competition_family("Austria · Bundesliga")
    germany_two = _competition_family("Germany · 2. Bundesliga")
    germany_three = _competition_family("Germany · 3. Liga")

    assert len({germany, austria, germany_two, germany_three}) == 4


def test_romanian_divisions_remain_separate():
    first = _competition_family("Romania · Liga I")
    second = _competition_family("Romania · Liga II")
    third = _competition_family("Romania · Liga III - Serie 1")

    assert first == "romania liga i"
    assert second == "romania liga ii"
    assert third == "romania liga iii serie 1"
    assert len({first, second, third}) == 3


def test_brazilian_serie_a_is_not_italian_serie_a():
    brazil = _competition_family(
        "Brazil · Campeonato Brasileiro Série A"
    )
    italy = _competition_family("Italy · Serie A")

    assert brazil == "brazil serie a"
    assert italy == "italy serie a"
    assert brazil != italy


def test_premier_league_cup_is_not_the_league():
    cup = _competition_family("England · Premier League Cup")
    league = _competition_family("England · Premier League")

    assert cup != league


def test_coppa_italia_serie_c_is_not_the_main_cup():
    division_cup = _competition_family("Italy · Coppa Italia Serie C")
    main_cup = _competition_family("Italy · Coppa Italia")

    assert division_cup != main_cup


def test_afc_champions_league_is_not_european_recommendation():
    assert not is_european_competition(
        "International · AFC Champions League Elite"
    )


@pytest.mark.parametrize(
    "label",
    [
        "Algeria · Ligue 1",
        "France · Ligue 1",
        "Guatemala · Liga Nacional",
        "Spain · La Liga",
        "International · AFC Champions League Elite",
        "International · AFC Champions League Two",
        "International · AGCFF Gulf Champions League",
        "International · UEFA Champions League Women",
        "Germany · U19 Bundesliga",
        "Germany · Frauen Bundesliga",
        "Romania · Liga III - Serie 1",
        "Brazil · Campeonato Brasileiro Série A",
    ],
)
def test_recommendations_use_exact_same_canonical_family(label):
    assert recommendation_competition_family(label) == _competition_family(label)


def test_mexico_liga_mx_femenil_is_separate_from_mens_league():
    mens = _competition_family("Mexico · Liga MX")
    womens = _competition_family("Mexico · Liga MX Femenil")

    assert mens != womens
    assert not is_senior_competition("Mexico · Liga MX Femenil")


def test_swiss_womens_super_league_is_separate_from_mens_league():
    mens = _competition_family("Switzerland · Super League")
    womens = _competition_family(
        "Switzerland · AXA Women’s Super League"
    )

    assert mens == "switzerland super league"
    assert womens != mens


def test_belgian_challenger_pro_league_is_separate():
    first = _competition_family("Belgique · Jupiler Pro League")
    second = _competition_family("Belgique · Challenger Pro League")

    assert first == "belgium pro league"
    assert second == "belgium challenger pro league"
    assert first != second


def test_spanish_primera_rfef_is_not_la_liga():
    primera = _competition_family(
        "Espagne · Primera División RFEF - Group 2"
    )
    primera_liga = _competition_family("Espagne · La Liga")

    assert primera == "spain primera rfef group 2"
    assert primera != primera_liga


def test_suriname_eerste_divisie_is_not_netherlands_eerste_divisie():
    suriname = _competition_family("Suriname · Eerste Divisie")
    netherlands = _competition_family("Pays-Bas · Eerste Divisie")

    assert suriname == "suriname eerste divisie"
    assert netherlands == "netherlands eerste divisie"
    assert suriname != netherlands


def test_romanian_liga_iii_series_are_kept_separate():
    first = _competition_family("Romania · Liga III - Serie 1")
    second = _competition_family("Romania · Liga III - Serie 2")
    eighth = _competition_family("Romania · Liga III - Serie 8")

    assert first == "romania liga iii serie 1"
    assert second == "romania liga iii serie 2"
    assert eighth == "romania liga iii serie 8"
    assert len({first, second, eighth}) == 3


def test_concacaf_caribbean_championship_has_its_own_family():
    family = _competition_family(
        "International · CONCACAF Caribbean Club Championship"
    )

    assert family == "concacaf caribbean club championship"
    assert not is_european_competition(
        "International · CONCACAF Caribbean Club Championship"
    )


@pytest.mark.parametrize(
    "label",
    [
        "Mexico · Liga MX Femenil",
        "Switzerland · AXA Women’s Super League",
        "Belgique · Challenger Pro League",
        "Espagne · Primera División RFEF - Group 2",
        "Suriname · Eerste Divisie",
        "Romania · Liga III - Serie 8",
        "International · CONCACAF Caribbean Club Championship",
    ],
)
def test_v2_labels_match_between_prediction_and_recommendations(label):
    assert recommendation_competition_family(label) == _competition_family(label)


def test_spanish_rfef_groups_are_isolated():
    primera = _competition_family(
        "Espagne · Primera División RFEF - Group 2"
    )
    segunda_1 = _competition_family(
        "Espagne · Segunda División RFEF - Group 1"
    )
    segunda_2 = _competition_family(
        "Espagne · Segunda División RFEF - Group 2"
    )
    tercera_3 = _competition_family(
        "Espagne · Tercera División RFEF - Group 3"
    )
    tercera_11 = _competition_family(
        "Espagne · Tercera División RFEF - Group 11"
    )

    assert primera == "spain primera rfef group 2"
    assert segunda_1 == "spain segunda rfef group 1"
    assert segunda_2 == "spain segunda rfef group 2"
    assert tercera_3 == "spain tercera rfef group 3"
    assert tercera_11 == "spain tercera rfef group 11"
    assert len({
        primera, segunda_1, segunda_2, tercera_3, tercera_11
    }) == 5
