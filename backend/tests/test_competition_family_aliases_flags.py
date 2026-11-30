import pytest

from backend.app.prediction_engine import _competition_family


@pytest.mark.parametrize(("left", "right"), [
    ("1. Fußball-Bundesliga 2023/2024", "Allemagne · Bundesliga"),
    ("Germany · Bundesliga", "Europe · Bundesliga"),
    ("2. Fußball-Bundesliga 2025/2026", "Europe · 2. Bundesliga"),
    ("2. Bundesliga 2026/27 (Herren)", "2. Fußball-Bundesliga"),
    ("Europe · Bundesliga autrichienne", "Autriche · Bundesliga"),
    ("Espagne · La Liga", "Spain · Primera Division"),
    ("Europe · LaLiga 2", "Spain · Segunda Division"),
    ("France Ligue 1 2023/2024", "France · Ligue 1"),
    ("Europe · Ligue 2", "France Ligue 2 2024/2025"),
    ("Europe · Championship anglais", "England · Championship"),
    ("Europe · Serie A", "Italie · Serie A"),
    ("Italy · Serie A", "Italie · Serie A"),
    ("Europe · UEFA Champions League", "Champions League 2026/2027"),
])
def test_known_provider_aliases_share_the_same_family(left, right):
    assert _competition_family(left) == _competition_family(right)


def test_country_and_divisions_are_kept_separate():
    germany = _competition_family("Allemagne · Bundesliga")
    austria = _competition_family("Autriche · Bundesliga")
    germany_two = _competition_family("Allemagne · 2. Bundesliga")
    germany_three = _competition_family("3. Liga 2026/2027")
    germany_three_openligadb = _competition_family(
        "3. Fußball-Bundesliga 2024/2025"
    )

    assert germany == "germany bundesliga"
    assert austria == "austria bundesliga"
    assert germany_two == "germany 2 bundesliga"
    assert germany_three == "germany 3 liga"
    assert germany_three_openligadb == germany_three
    assert len({germany, austria, germany_two, germany_three}) == 4


def test_spanish_and_french_divisions_are_separate():
    assert _competition_family("Espagne · La Liga") != _competition_family("Espagne · LaLiga 2")
    assert _competition_family("France · Ligue 1") != _competition_family("France · Ligue 2")


def test_domestic_league_and_continental_cup_are_separate():
    assert _competition_family("Italie · Serie A") != _competition_family("UEFA Champions League")
    assert _competition_family("South America · Copa Libertadores") == "south america copa libertadores"


def test_ambiguous_serie_a_does_not_borrow_italian_or_brazilian_history():
    ambiguous = _competition_family("Serie A")
    assert ambiguous not in {"italy serie a", "brazil serie a"}
