from backend.app.main import _llm_traceability_violation


def report():
    return {
        "match": {"kickoff": "2026-12-05T12:30:00+00:00"},
        "unified_context": {"coverage": {"availability": 0, "lineups": 0}},
        "pre_match_analysis": {
            "model": {
                "home_team_form": {"record_counts": {"wins": 3, "draws": 1, "losses": 6}},
                "away_team_form": {"record_counts": {"wins": 6, "draws": 2, "losses": 2}},
            }
        },
    }


def test_accepts_traceable_answer():
    answer = "Le match a lieu le 2026-12-05. Chelsea compte 3 victoires, 1 nuls et 6 défaites."
    assert _llm_traceability_violation(answer, report()) is None


def test_rejects_wrong_date():
    answer = "Le match a lieu le 2026-11-27."
    assert "date erronée" in _llm_traceability_violation(answer, report())


def test_rejects_invented_availability():
    answer = "Caicedo est blessé."
    assert "disponibilité inventée" in _llm_traceability_violation(answer, report())


def test_allows_negated_injury_discussion():
    answer = "Sans inventer de blessure, les probabilités restent 38,4 % à domicile."
    assert _llm_traceability_violation(answer, report()) is None


def test_allows_explicitly_unavailable_injury_data():
    answer = "Les données de blessure ne sont pas disponibles dans le contexte."
    assert _llm_traceability_violation(answer, report()) is None


def test_rejects_wrong_record_counts():
    answer = "Chelsea compte 3 victoires, 3 nuls et 4 défaites."
    assert "décompte erroné" in _llm_traceability_violation(answer, report())


def test_rejects_truncated_answer():
    answer = "Chelsea compte 3 victoires, 1 nuls et 6 défaites, mais"
    assert "tronquée" in _llm_traceability_violation(answer, report())


def rich_report():
    value = report()
    value["match"].update({
        "home_team": "Chelsea FC", "away_team": "Liverpool FC",
        "home_score": None, "away_score": None,
    })
    value["unified_context"].update({
        "coverage": {"availability": 0, "lineups": 0},
        "fusion": {"xi": {"home": {"xi_probable": [{"name": "Cole Palmer"}]}, "away": {"xi_probable": [{"name": "Mohamed Salah"}]}}},
    })
    value["lineup_availability"] = {"status": "partial", "lineup_consensus": {"status": "source_conflict"}}
    value["api_football_odds"] = {"status": "stale"}
    value["real_odds_available"] = False
    return value


def test_rejects_invented_player():
    answer = "Le joueur Erling Haaland sera titulaire."
    assert "joueur absent du contexte" in _llm_traceability_violation(answer, rich_report())


def test_rejects_wrong_opponent():
    answer = "Chelsea affronte Manchester City."
    assert "équipe absente" in _llm_traceability_violation(answer, rich_report())


def test_rejects_absence_claim_when_unknown():
    answer = "Aucune blessure n'est signalée à Chelsea."
    assert "disponibilité inventée" in _llm_traceability_violation(answer, rich_report())


def test_rejects_stale_odds_presented_as_fresh():
    answer = "La cote réelle de Chelsea est de 2,10."
    assert "cote présentée" in _llm_traceability_violation(answer, rich_report())


def test_rejects_consensus_despite_source_conflict():
    answer = "La composition confirmée fait consensus."
    violation = _llm_traceability_violation(answer, rich_report())
    assert violation is not None


def test_rejects_xg_without_context():
    answer = "Chelsea produit 1,8 xG par match."
    assert "xG absent" in _llm_traceability_violation(answer, rich_report())


def test_rejects_finished_match_presented_as_future():
    value = rich_report()
    value["match"].update({"home_score": 2, "away_score": 1})
    answer = "Le match va se jouer avec ces probabilités."
    assert "match terminé" in _llm_traceability_violation(answer, value)


def test_accepts_known_player_and_opponent():
    answer = "Cole Palmer et Mohamed Salah sont dans le XI probable ; Chelsea affronte Liverpool."
    assert _llm_traceability_violation(answer, rich_report()) is None
