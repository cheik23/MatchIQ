from datetime import datetime, timedelta, timezone

from backend.app.providers import _normalize_match


def make_match(kickoff, home_score=0, away_score=0):
    return {
        "matchID": 987654321,
        "leagueName": "MatchIQ Test",
        "matchDateTimeUTC": kickoff.isoformat(),
        "team1": {"teamName": "Équipe domicile"},
        "team2": {"teamName": "Équipe extérieure"},
        "matchResults": [
            {
                "resultTypeID": 2,
                "pointsTeam1": home_score,
                "pointsTeam2": away_score,
            }
        ],
    }


def test_future_fixture_never_exposes_score():
    future = datetime.now(timezone.utc) + timedelta(days=2)
    result = _normalize_match(make_match(future), shortcut="test", season=2026)

    assert result is not None
    assert result["home_score"] is None
    assert result["away_score"] is None


def test_past_fixture_keeps_final_score():
    past = datetime.now(timezone.utc) - timedelta(days=2)
    result = _normalize_match(
        make_match(past, home_score=2, away_score=1),
        shortcut="test",
        season=2026,
    )

    assert result is not None
    assert result["home_score"] == 2
    assert result["away_score"] == 1
