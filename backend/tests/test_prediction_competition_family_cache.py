from backend.app.prediction_engine import (
    _competition_family,
    _competition_family_cached,
)


def test_competition_family_cache_preserves_results_and_reuses_them():
    before = _competition_family_cached.cache_info().hits

    expected = _competition_family("Europe · Serie A")
    assert expected == "italy serie a"

    for _ in range(10):
        assert _competition_family("Europe · Serie A") == expected

    after = _competition_family_cached.cache_info().hits
    assert after >= before + 10


def test_competition_family_wrapper_accepts_non_string_values():
    assert _competition_family(None) == _competition_family("")
    value = ["Serie A"]
    assert _competition_family(value) == _competition_family(str(value))
