from backend.app.prediction_engine import _competition_family


def test_brazilian_serie_a_is_separate_from_italian_serie_a():
    brazil = _competition_family("Brazil · Campeonato Brasileiro Série A")
    italy_fr = _competition_family("Italie · Serie A")
    italy_en = _competition_family("Italy · Serie A")

    assert brazil == "brazil serie a"
    assert italy_fr == "italy serie a"
    assert italy_en == "italy serie a"
    assert brazil != italy_fr
    assert brazil != italy_en


def test_season_suffix_does_not_split_italian_serie_a():
    assert _competition_family("Italie · Serie A 2024/2025") == "italy serie a"
    assert _competition_family("Italy · Serie A 2025/2026") == "italy serie a"


def test_ambiguous_serie_a_is_not_assigned_to_a_country():
    ambiguous = _competition_family("Serie A")
    assert ambiguous not in {"italy serie a", "brazil serie a"}
