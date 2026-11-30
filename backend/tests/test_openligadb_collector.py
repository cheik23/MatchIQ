from __future__ import annotations

import httpx
import pytest

from backend.app.collection_engine import StagingStore
from backend.app.openligadb_collector import (
    DEFAULT_MIN_INTERVAL_SECONDS,
    OpenLigaDBClient,
    OpenLigaDBError,
    collect_league_season,
)


def test_openligadb_client_fetches_public_catalogue_without_api_key():
    requested = []

    def handler(request):
        requested.append(request.url.path)
        return httpx.Response(200, json=[
            {"leagueShortcut": "bl1", "leagueName": "Bundesliga", "sport": {"sportName": "Fußball"}},
            {"leagueShortcut": "nhl", "leagueName": "Hockey", "sport": {"sportName": "Ice Hockey"}},
        ])

    client = OpenLigaDBClient(
        transport=httpx.MockTransport(handler),
        min_interval_seconds=DEFAULT_MIN_INTERVAL_SECONDS,
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        leagues = client.fetch_available_leagues(2026)
    finally:
        client.close()

    assert requested == ["/getavailableleagues/2026"]
    assert [row["leagueShortcut"] for row in leagues] == ["bl1"]


def test_openligadb_client_uses_cache_and_no_retry_on_429():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json=[{"groupOrderID": 1}])

    client = OpenLigaDBClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        first = client.fetch_groups("bl1", 2026)
        second = client.fetch_groups("bl1", 2026)
    finally:
        client.close()

    assert first == second == [{"groupOrderID": 1}]
    assert calls == ["/getavailablegroups/bl1/2026"]


def test_openligadb_429_stops_without_retry():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(429, json={"message": "rate limited"})

    client = OpenLigaDBClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(OpenLigaDBError, match="429"):
            client.fetch_groups("bl1", 2026)
    finally:
        client.close()

    assert calls == ["/getavailablegroups/bl1/2026"]


def test_openligadb_client_rejects_aggressive_rate_configuration():
    with pytest.raises(ValueError, match="2 secondes"):
        OpenLigaDBClient(min_interval_seconds=1.0)


class FakeOpenLigaDB:
    def __init__(self):
        self.matchday_calls = 0

    def fetch_groups(self, shortcut, season):
        return [{"groupOrderID": 1, "groupName": "Matchday 1"}]

    def fetch_teams(self, shortcut, season):
        return [{"teamID": 11, "teamName": "Alpha FC"}]

    def fetch_table(self, shortcut, season):
        return [{"teamID": 11, "teamName": "Alpha FC", "points": 3}]

    def fetch_group_table(self, shortcut, season):
        return [{"teamID": 11, "teamName": "Alpha FC", "points": 3}]

    def fetch_goal_getters(self, shortcut, season):
        return [{"goalGetterID": 7, "goalGetterName": "Player One", "goalCount": 1}]

    def fetch_result_types(self):
        return [{"resultTypeID": 2, "resultTypeName": "Endergebnis"}]

    def fetch_matchday_changed_at(self, shortcut, season, group_id):
        return "2026-11-30T09:00:00Z"

    def fetch_matchday_matches(self, shortcut, season, group_id):
        self.matchday_calls += 1
        return [{
            "matchID": 1001,
            "matchDateTimeUTC": "2026-08-15T13:30:00Z",
            "matchIsFinished": True,
            "team1": {"teamId": 11, "teamName": "Alpha FC"},
            "team2": {"teamId": 12, "teamName": "Beta FC"},
            "matchResults": [{"resultTypeID": 2, "pointsTeam1": 1, "pointsTeam2": 0}],
        }]

    def fetch_match(self, match_id):
        return {"matchID": match_id, "matchDetails": {"goals": []}}


def test_full_season_collection_is_incremental_and_stays_in_staging(tmp_path):
    store = StagingStore(tmp_path / "collection-staging.sqlite3")
    client = FakeOpenLigaDB()

    first = collect_league_season(
        client, store, league_shortcut="bl1", season=2026
    )
    second = collect_league_season(
        client, store, league_shortcut="bl1", season=2026
    )

    assert first.groups_seen == 1
    assert first.groups_changed == 1
    assert first.match_count == 1
    assert second.groups_seen == 1
    assert second.groups_changed == 0
    assert second.match_count == 0
    assert client.matchday_calls == 1
    assert first.staging_path.endswith("collection-staging.sqlite3")
    assert store.counts()["observations"] >= 7

    with store._connect() as conn:
        match_rows = conn.execute(
            "SELECT payload_json, license_id, attribution FROM raw_observations WHERE dataset='matches'"
        ).fetchall()
    assert len(match_rows) == 1
    assert '"matchID":1001' in match_rows[0]["payload_json"]
    assert match_rows[0]["license_id"] == "ODbL-1.0"
    assert "OpenLigaDB" in match_rows[0]["attribution"]


def test_match_details_are_optional_and_provenance_preserved(tmp_path):
    store = StagingStore(tmp_path / "staging.sqlite3")
    client = FakeOpenLigaDB()

    report = collect_league_season(
        client,
        store,
        league_shortcut="bl1",
        season=2026,
        include_match_details=True,
    )

    assert report.match_details_count == 1
    with store._connect() as conn:
        detail = conn.execute(
            "SELECT payload_json, source_url FROM raw_observations WHERE dataset='match_details'"
        ).fetchone()
    assert detail is not None
    assert '"matchID":1001' in detail["payload_json"]
    assert detail["source_url"].endswith("/getmatchdata/1001")


def test_league_and_season_inputs_are_validated(tmp_path):
    store = StagingStore(tmp_path / "staging.sqlite3")
    client = FakeOpenLigaDB()
    with pytest.raises(ValueError):
        collect_league_season(client, store, league_shortcut="../bl1", season=2026)
    with pytest.raises(ValueError):
        collect_league_season(client, store, league_shortcut="bl1", season=2200)



def test_openligadb_404_is_distinguished_from_rate_limit():
    from backend.app.openligadb_collector import OpenLigaDBNotFound

    client = OpenLigaDBClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(OpenLigaDBNotFound):
            client.fetch_group_table("bl1", 2026)
    finally:
        client.close()


class FakeOpenLigaDBWithoutGroups(FakeOpenLigaDB):
    def fetch_groups(self, shortcut, season):
        return []

    def fetch_season_matches(self, shortcut, season):
        return [{
            "matchID": 2002,
            "team1": {"teamId": 11, "teamName": "Alpha FC"},
            "team2": {"teamId": 12, "teamName": "Beta FC"},
            "matchResults": [],
        }]


def test_openligadb_competition_without_groups_uses_season_schedule(tmp_path):
    store = StagingStore(tmp_path / "staging.sqlite3")
    report = collect_league_season(
        FakeOpenLigaDBWithoutGroups(),
        store,
        league_shortcut="WM2026",
        season=2026,
    )
    assert report.groups_seen == 0
    assert report.groups_changed == 0
    assert report.match_count == 1
    with store._connect() as conn:
        row = conn.execute(
            "SELECT source_url, payload_json FROM raw_observations WHERE dataset='matches'"
        ).fetchone()
    assert row["source_url"].endswith("/getmatchdata/WM2026/2026")
    assert '"matchID":2002' in row["payload_json"]


def test_openligadb_non_404_group_table_error_is_not_swallowed(tmp_path):
    from backend.app.openligadb_collector import OpenLigaDBError

    class RateLimited(FakeOpenLigaDB):
        def fetch_group_table(self, shortcut, season):
            raise OpenLigaDBError("HTTP 429")

    store = StagingStore(tmp_path / "staging.sqlite3")
    client = RateLimited()
    with pytest.raises(OpenLigaDBError, match="429"):
        collect_league_season(client, store, league_shortcut="bl1", season=2026)
    with store._connect() as conn:
        run = conn.execute("SELECT status, error FROM collection_runs").fetchone()
    assert run["status"] == "failed"
    assert "429" in run["error"]



def test_openligadb_preserves_uppercase_league_shortcuts():
    requested = []

    def handler(request):
        requested.append(request.url.path)
        return httpx.Response(200, json=[{"groupOrderID": 1}])

    client = OpenLigaDBClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        assert client.fetch_groups("HSM", 2026) == [{"groupOrderID": 1}]
    finally:
        client.close()
    assert requested == ["/getavailablegroups/HSM/2026"]
