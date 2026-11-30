from backend.app.main import _with_form_counts_for_llm


def test_form_counts_are_calculated_exactly_and_input_is_unchanged():
    original = {
        "home_team_form": {"form": "LLDWDLDDWW", "matches_used": 10},
        "away_team_form": {"form": "DLDLWDLDLW", "matches_used": 10},
    }

    enriched = _with_form_counts_for_llm(original)

    assert enriched["home_team_form"]["record_counts"] == {
        "wins": 3, "draws": 4, "losses": 3, "matches_counted": 10
    }
    assert enriched["away_team_form"]["record_counts"] == {
        "wins": 2, "draws": 4, "losses": 4, "matches_counted": 10
    }
    assert "record_counts" not in original["home_team_form"]
    assert "record_counts" not in original["away_team_form"]


def test_unknown_form_does_not_get_invented_counts():
    original = {
        "home_team_form": {"form": "W?DL", "matches_used": 4},
        "away_team_form": {"form": "", "matches_used": 0},
    }

    enriched = _with_form_counts_for_llm(original)

    assert "record_counts" not in enriched["home_team_form"]
    assert "record_counts" not in enriched["away_team_form"]
