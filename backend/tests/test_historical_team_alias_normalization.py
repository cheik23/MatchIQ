import pytest

from backend.app.prediction_engine import _text_key


@pytest.mark.parametrize(
    ("calendar_name", "history_name"),
    [
        ("Grenoble", "Grenoble Foot 38"),
        ("TSV Eintracht Braunschweig", "Eintracht Braunschweig"),
        ("Real Sociedad II", "Real Sociedad B"),
        ("Cremonese", "US Cremonese"),
    ],
)
def test_verified_team_aliases_match_history(calendar_name, history_name):
    assert _text_key(calendar_name) == _text_key(history_name)
