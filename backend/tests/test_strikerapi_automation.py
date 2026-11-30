from datetime import datetime, timezone, timedelta

from backend.app.strikerapi_automation import (
    automatic_enrich_match, league_for_competition,
    is_english_premier_competition,
)


def test_all_supported_leagues_are_mapped_and_unknown_competitions_are_not_guessed():
    assert league_for_competition("England · Premier League") is None
    assert league_for_competition("France · Ligue 1") == "ligue1"
    assert league_for_competition("Germany · Bundesliga") == "bundesliga"
    assert league_for_competition("Scottish Premiership") == "scotland"
    assert league_for_competition("Saudi Pro League") is None
    assert league_for_competition("France · Ligue 1 U19") is None
    assert league_for_competition("Brazil Serie A") == "brazil"
    assert league_for_competition("Spain · La Liga 2") is None
    assert league_for_competition("Germany · 2. Bundesliga") is None


def _match(kickoff, *, score=None, competition="France · Ligue 1"):
    return {
        "id": "fixture-local-1", "competition": competition,
        "home_team": "Paris Saint-Germain", "away_team": "Marseille",
        "kickoff": kickoff,
        "home_score": score[0] if score else None,
        "away_score": score[1] if score else None,
    }


def _game(kickoff, *, status="scheduled", score=(None, None)):
    return {
        "game_id": "striker-501", "starts_at": kickoff, "status": status,
        "home": {"team_id": "11", "name": "Paris Saint-Germain", "score": score[0]},
        "away": {"team_id": "22", "name": "Marseille", "score": score[1]},
    }


def test_upcoming_selected_match_fetches_bookmaker_odds_once():
    kickoff = "2026-11-03T20:00:00+00:00"
    calls = []
    def fake(tool, params):
        calls.append((tool, params))
        if tool == "list_games":
            return {"games": [_game(kickoff)]}, {}, False, "2026-11-01T10:00:00+00:00"
        if tool == "get_odds":
            game = _game(kickoff)
            game["books"] = [{"provider": "Book A"}]
            return {"games": [game]}, {}, False, "2026-11-01T10:01:00+00:00"
        raise AssertionError(tool)
    result = automatic_enrich_match(
        _match(kickoff), fake, configured=True,
        now=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    assert result["status"] == "odds_fetched"
    assert result["game_id"] == "striker-501"
    assert [x[0] for x in calls] == ["list_games", "get_odds"]
    assert calls[0][1]["league"] == "ligue1"


def test_maximum_depth_requests_one_league_wide_team_stats_call():
    kickoff = "2026-11-03T20:00:00+00:00"
    calls = []
    def fake(tool, params):
        calls.append((tool, params))
        if tool == "list_games":
            return {"games": [_game(kickoff)]}, {}, True, "2026-11-01T10:00:00+00:00"
        if tool == "get_odds":
            game = _game(kickoff)
            game["books"] = []
            return {"games": [game]}, {}, False, "2026-11-01T10:01:00+00:00"
        if tool == "get_team_stats":
            return {"season": params["season"], "teams": [{"team_id": "11", "games": 10}, {"team_id": "22", "games": 10}]}, {}, False, "2026-11-01T10:02:00+00:00"
        raise AssertionError(tool)
    result = automatic_enrich_match(
        _match(kickoff), fake, configured=True, include_team_stats=True,
        now=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    assert result["team_stats_requested"] is True
    assert [x[0] for x in calls] == ["list_games", "get_odds", "get_team_stats"]
    team_stats_request = next(x[1] for x in calls if x[0] == "get_team_stats")
    assert team_stats_request == {"season": 2026, "league": "ligue1"}


def test_finished_match_fetches_detailed_game_stats_only_after_final_status():
    kickoff = "2026-10-30T20:00:00+00:00"
    calls = []
    def fake(tool, params):
        calls.append(tool)
        if tool == "list_games":
            return {"games": [_game(kickoff, status="final", score=(2, 1))]}, {}, False, "2026-11-01T10:00:00+00:00"
        if tool == "get_game":
            return {"game": {"status": "final"}, "team_stats": [{"xg": 2.0}], "players": []}, {}, False, "2026-11-01T10:01:00+00:00"
        raise AssertionError(tool)
    result = automatic_enrich_match(
        _match(kickoff, score=(2, 1)), fake, configured=True,
        now=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    assert result["status"] == "match_stats_fetched"
    assert calls == ["list_games", "get_game"]


def test_mismatch_ambiguous_or_non_final_games_do_not_fetch_stats_or_odds():
    kickoff = "2026-10-30T20:00:00+00:00"
    calls = []
    def fake(tool, params):
        calls.append(tool)
        return {"games": [_game(kickoff, status="scheduled", score=(None, None))]}, {}, False, "2026-11-01T10:00:00+00:00"
    result = automatic_enrich_match(
        _match(kickoff, score=(2, 1)), fake, configured=True,
        now=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    assert result["status"] == "match_not_final"
    assert calls == ["list_games"]


def test_unconfigured_and_unsupported_competitions_make_no_external_calls():
    calls = []
    def fake(*args):
        calls.append(args)
        raise AssertionError("no external calls expected")
    kickoff = "2026-11-03T20:00:00+00:00"
    assert automatic_enrich_match(_match(kickoff), fake, configured=False)["status"] == "not_configured"
    assert automatic_enrich_match(
        _match(kickoff, competition="Saudi Pro League"), fake, configured=True,
    )["status"] == "unsupported_competition"
    assert calls == []


def test_fixture_matching_accepts_known_team_aliases_without_loose_fuzzy_matching():
    from backend.app.strikerapi_automation import _same_fixture
    local = _match("2026-11-03T20:00:00+00:00")
    local["home_team"] = "Paris SG"
    local["away_team"] = "OM"
    source = _game("2026-11-03T20:00:00+00:00")
    assert _same_fixture(local, source) is True
    source["away"]["name"] = "Marseille City"  # must remain a different identity
    assert _same_fixture(local, source) is False


def test_http_429_and_5xx_errors_are_classified():
    from fastapi import HTTPException
    kickoff = "2026-11-03T20:00:00+00:00"
    match = _match(kickoff)
    now = datetime(2026, 11, 1, tzinfo=timezone.utc)

    def provider_429(tool, params):
        raise HTTPException(status_code=429, detail="Limite StrikerAPI atteinte")
    limited = automatic_enrich_match(match, provider_429, configured=True, now=now)
    assert limited["status"] == "provider_rate_limited"
    assert limited["error_http_status"] == 429
    assert limited["retryable_after_backoff"] is True

    def provider_503(tool, params):
        raise HTTPException(status_code=503, detail="Service unavailable")
    failed = automatic_enrich_match(match, provider_503, configured=True, now=now)
    assert failed["status"] == "provider_server_error_refunded"
    assert failed["error_http_status"] == 503
    assert failed["retryable_after_backoff"] is True

    def local_budget_429(tool, params):
        raise HTTPException(status_code=429, detail="Appel refusé avant réseau : budget dépensable actuel 1")
    blocked = automatic_enrich_match(match, local_budget_429, configured=True, now=now)
    assert blocked["status"] == "budget_blocked"
    assert blocked["retryable_after_backoff"] is False


def test_anti_repeat_budget_block_is_reported_without_retry():
    from fastapi import HTTPException
    kickoff = "2026-11-03T20:00:00+00:00"
    match = _match(kickoff)

    def suppressed(tool, params):
        raise HTTPException(
            status_code=429,
            detail="Anti-répétition MatchIQ : requête identique récente. Aucun appel réseau.",
        )

    result = automatic_enrich_match(
        match, suppressed, configured=True,
        now=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    assert result["status"] == "retry_suppressed"
    assert result["retryable_after_backoff"] is False

# MATCHIQ_EPL_EUROPE_ALIAS_TESTS_V1
def test_espn_europe_premier_league_alias_is_recognized_strictly():
    assert is_english_premier_competition("Europe · Premier League") is True
    assert is_english_premier_competition("England · Premier League") is True
    assert is_english_premier_competition("English Premier League") is True
    assert is_english_premier_competition("Premier League") is True

    # Ne pas assimiler les compétitions homonymes ou les divisions voisines.
    assert is_english_premier_competition("Scottish Premiership") is False
    assert is_english_premier_competition("Saudi Pro League") is False
    assert is_english_premier_competition("Indian Premier League") is False
    assert is_english_premier_competition("Bangladesh Premier League") is False
    assert is_english_premier_competition("Europe · Premier League 2") is False
    assert is_english_premier_competition("Europe · Women's Premier League") is False


def test_europe_premier_league_uses_default_strikerapi_competition_context():
    from datetime import datetime, timezone

    kickoff = "2026-11-03T20:00:00+00:00"
    calls = []

    def fake(tool, params):
        calls.append((tool, dict(params)))
        if tool == "list_games":
            return {"games": [{
                "game_id": "epl-alias-test",
                "starts_at": kickoff,
                "status": "scheduled",
                "home": {"name": "Newcastle United"},
                "away": {"name": "Everton"},
            }]}, {}, False, "2026-11-01T10:00:00+00:00"
        if tool == "get_odds":
            return {"games": [{"game_id": "epl-alias-test", "starts_at": kickoff, "status": "scheduled", "home": {"name": "Newcastle United"}, "away": {"name": "Everton"}, "books": []}]}, {}, False, "2026-11-01T10:01:00+00:00"
        raise AssertionError(f"Unexpected StrikerAPI tool: {tool}")

    match = {
        "id": "espn-eng.1-test",
        "competition": "Europe · Premier League",
        "home_team": "Newcastle United",
        "away_team": "Everton",
        "kickoff": kickoff,
    }
    result = automatic_enrich_match(
        match, fake, configured=True,
        now=datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc),
    )

    assert result["status"] == "odds_not_found"
    assert [item[0] for item in calls] == ["list_games", "get_odds"]
    assert "league" not in calls[0][1]
    assert calls[0][1]["date"] == "2026-11-03"
    assert calls[1][1] == {"game_id": "epl-alias-test"}

