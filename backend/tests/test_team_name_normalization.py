from backend.app.prediction_engine import _text_key

def test_paris_team_aliases_are_equivalent():
    assert _text_key("Paris SG") == _text_key("Paris Saint-Germain")
    assert _text_key("PSG") == _text_key("Paris Saint-Germain")
