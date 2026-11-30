from datetime import datetime, timedelta, timezone

from backend.app.historical_quality_audit import canonical_team
from backend.app.prediction_engine import (
    _dedupe_historical_rows,
    build_pre_match_prediction,
)


def test_known_ligue1_aliases_share_one_identity():
    assert canonical_team("PSG", "france ligue 1") == canonical_team(
        "Paris Saint-Germain FC", "france ligue 1"
    )
    assert canonical_team("Marseille", "france ligue 1") == canonical_team(
        "Olympique de Marseille", "france ligue 1"
    )


def test_alias_duplicates_are_deduplicated_in_memory():
    rows = [
        {
            "competition": "France · Ligue 1",
            "home_team": "Paris Saint-Germain FC",
            "away_team": "Olympique de Marseille",
            "kickoff": "2025-01-10T20:00:00+00:00",
            "home_score": 2,
            "away_score": 1,
            "data_source": "openfootball",
        },
        {
            "competition": "France · Ligue 1",
            "home_team": "PSG",
            "away_team": "Marseille",
            "kickoff": "2025-01-10T20:00:00+00:00",
            "home_score": 2,
            "away_score": 1,
            "data_source": "espn",
        },
    ]

    assert len(_dedupe_historical_rows(rows)) == 1


def test_pre_match_context_recognizes_team_aliases():
    history = []

    for i in range(25):
        if i % 2 == 0:
            home, away = "Paris Saint-Germain FC", "Olympique de Marseille"
            home_score, away_score = 2, 0
        else:
            home, away = "Olympique de Marseille", "PSG"
            home_score, away_score = 1, 2

        kickoff = (
            datetime(2025, 1, 1, 15, 0, tzinfo=timezone.utc)
            + timedelta(days=i)
        ).isoformat()

        history.append({
            "id": f"synthetic-{i}",
            "competition": "France · Ligue 1",
            "home_team": home,
            "away_team": away,
            "kickoff": kickoff,
            "home_score": home_score,
            "away_score": away_score,
            "data_source": "synthetic_test",
        })

    target = {
        "id": "synthetic-target",
        "competition": "France · Ligue 1",
        "home_team": "PSG",
        "away_team": "Marseille",
        "kickoff": "2025-02-10T15:00:00+00:00",
        "home_score": None,
        "away_score": None,
        "data_source": "synthetic_test",
    }

    report = build_pre_match_prediction(target, history)
    model = report["model"]

    assert model["home_context_matches"] == 10
    assert model["away_context_matches"] == 10
    assert model["home_team_form"]["matches_used"] == 10
    assert model["away_team_form"]["matches_used"] == 10


def test_italian_serie_a_aliases_are_competition_scoped():
    from backend.app.historical_quality_audit import canonical_team

    assert canonical_team("ACF Fiorentina", "italy serie a") ==            canonical_team("Fiorentina", "italy serie a")

    assert canonical_team("Atalanta BC", "italy serie a") ==            canonical_team("Atalanta", "italy serie a")

    # The Italian aliases must not leak into another competition.
    assert canonical_team("Atalanta BC", "premier league") !=            canonical_team("Atalanta", "premier league")


def test_brazil_serie_a_aliases_are_competition_scoped():
    assert canonical_team("Atlético-MG", "brazil serie a") == "atletico mineiro"
    assert canonical_team("CA Mineiro", "brazil serie a") == "atletico mineiro"
    assert canonical_team("Atlético Mineiro", "brazil serie a") == "atletico mineiro"
    assert canonical_team("Cruzeiro", "brazil serie a") == "cruzeiro"
    assert canonical_team("Cruzeiro EC", "brazil serie a") == "cruzeiro"

    # Les alias brésiliens ne doivent pas s'appliquer à une autre compétition.
    assert canonical_team("CA Mineiro", "premier league") != canonical_team(
        "Atlético-MG", "premier league"
    )


def test_pre_match_context_recognizes_brazilian_team_aliases():
    history = []

    for i in range(10):
        kickoff = (
            datetime(2026, 1, 1, 15, 0, tzinfo=timezone.utc)
            + timedelta(days=i)
        ).isoformat()

        history.append({
            "id": f"mineiro-{i}",
            "competition": "Brazil · Campeonato Brasileiro Série A",
            "home_team": "CA Mineiro",
            "away_team": f"Opponent Home {i}",
            "kickoff": kickoff,
            "home_score": 2,
            "away_score": 1,
            "data_source": "synthetic_test",
        })

        history.append({
            "id": f"cruzeiro-{i}",
            "competition": "Brazil · Campeonato Brasileiro Série A",
            "home_team": f"Opponent Away {i}",
            "away_team": "Cruzeiro EC",
            "kickoff": kickoff,
            "home_score": 0,
            "away_score": 1,
            "data_source": "synthetic_test",
        })

    target = {
        "id": "brazil-alias-target",
        "competition": "Brazil · Campeonato Brasileiro Série A",
        "home_team": "Atlético-MG",
        "away_team": "Cruzeiro",
        "kickoff": "2026-02-01T15:00:00+00:00",
        "home_score": None,
        "away_score": None,
        "data_source": "synthetic_test",
    }

    report = build_pre_match_prediction(target, history)
    model = report["model"]

    assert model["home_context_matches"] == 10
    assert model["away_context_matches"] == 10
    assert model["home_team_form"]["matches_used"] == 10
    assert model["away_team_form"]["matches_used"] == 10
