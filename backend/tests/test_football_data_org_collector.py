from __future__ import annotations

import json

import httpx
import pytest

from backend.app.collection_engine import StagingStore
from backend.app.football_data_org_collector import (
    ATTRIBUTION,
    COMPETITION_NAMES,
    LICENSE_ID,
    TOP_SEVEN_CODES,
    FootballDataOrgClient,
    FootballDataOrgError,
    collect_competition,
)


MATCH_RESPONSE = {
    "competition": {"id": 2021, "name": "Premier League", "code": "PL"},
    "season": {"id": 2026, "startDate": "2026-08-01", "endDate": "2027-05-31"},
    "resultSet": {"count": 1, "competitions": ["PL"]},
    "matches": [{
        "id": 999001,
        "utcDate": "2026-11-30T19:00:00Z",
        "status": "SCHEDULED",
        "homeTeam": {"id": 57, "name": "Arsenal"},
        "awayTeam": {"id": 61, "name": "Chelsea"},
        "score": {"fullTime": {"home": None, "away": None}},
    }],
}
STANDINGS_RESPONSE = {
    "competition": {"code": "PL"},
    "season": {"id": 2026},
    "standings": [{"type": "TOTAL", "table": []}],
}


def test_free_tier_competition_catalogue_is_the_seven_target_leagues():
    assert TOP_SEVEN_CODES == ("PL", "PD", "BL1", "SA", "FL1", "DED", "PPL")
    assert set(COMPETITION_NAMES) == set(TOP_SEVEN_CODES)


def test_token_is_required_and_never_part_of_the_public_api():
    with pytest.raises(ValueError, match="FOOTBALL_DATA_TOKEN"):
        FootballDataOrgClient(token="")


def test_official_attribution_is_present_in_observation_metadata():
    assert ATTRIBUTION == (
        "Football data provided by the Football-Data.org API "
        "(https://www.football-data.org/)."
    )
    assert LICENSE_ID == "FOOTBALL_DATA_ORG_TERMS_REVIEWED_2026-11-30"


def test_collect_current_matches_and_standings_into_isolated_staging(tmp_path):
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers.get("X-Auth-Token")))
        if request.url.path.endswith("/matches"):
            return httpx.Response(200, json=MATCH_RESPONSE)
        if request.url.path.endswith("/standings"):
            return httpx.Response(200, json=STANDINGS_RESPONSE)
        return httpx.Response(404)

    client = FootballDataOrgClient(
        "unit-test-secret",
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "football-data-org.sqlite3")
    try:
        report = collect_competition(
            client, store, competition_code="PL", include_standings=True
        )
    finally:
        client.close()

    assert report.season_id == 2026
    assert report.match_count == 1
    assert report.observations_inserted == 3
    assert seen == [
        ("/v4/competitions/PL/matches", "unit-test-secret"),
        ("/v4/competitions/PL/standings", "unit-test-secret"),
    ]
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT dataset, external_id, payload_json, license_id, attribution "
            "FROM raw_observations WHERE source='football_data_org' "
            "ORDER BY dataset"
        ).fetchall()
        run = conn.execute(
            "SELECT status, metadata_json FROM collection_runs "
            "WHERE source='football_data_org'"
        ).fetchone()
    assert [row["dataset"] for row in rows] == [
        "competition_seasons", "matches", "standings"
    ]
    assert rows[1]["external_id"] == "PL:999001"
    assert '"status":"SCHEDULED"' in rows[1]["payload_json"]
    assert rows[0]["license_id"] == LICENSE_ID
    assert rows[0]["attribution"] == ATTRIBUTION
    assert run["status"] == "completed"
    assert json.loads(run["metadata_json"])["scores"] == "delayed_on_free_tier"


def test_repeated_unchanged_collection_is_idempotent(tmp_path):
    def handler(request):
        return httpx.Response(
            200,
            json=MATCH_RESPONSE if request.url.path.endswith("/matches")
            else STANDINGS_RESPONSE,
        )

    client = FootballDataOrgClient(
        "unit-test-secret",
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "football-data-org.sqlite3")
    try:
        first = collect_competition(client, store, competition_code="PL")
        second = collect_competition(client, store, competition_code="PL")
    finally:
        client.close()

    assert first.observations_inserted == 3
    assert second.observations_inserted == 0
    assert second.observations_duplicated == 3
    assert store.counts()["observations"] == 3


def test_client_observes_six_second_minimum_and_stops_on_429():
    sleeps = []
    calls = []

    def handler(_request):
        calls.append(True)
        return httpx.Response(429)

    client = FootballDataOrgClient(
        "unit-test-secret",
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=sleeps.append,
    )
    try:
        with pytest.raises(FootballDataOrgError, match="429"):
            client.fetch_matches("PL")
        with pytest.raises(FootballDataOrgError, match="429"):
            client.fetch_matches("PL")
    finally:
        client.close()

    assert len(calls) == 2
    assert sleeps == [6.1]


def test_forbidden_or_unauthorized_token_fails_clearly():
    client = FootballDataOrgClient(
        "bad-token",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(403, json={"message": "restricted"})
        ),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(FootballDataOrgError, match="Accès refusé"):
            client.fetch_matches("PL")
    finally:
        client.close()
