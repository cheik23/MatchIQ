from __future__ import annotations

import httpx
import pytest

from backend.app.collection_engine import StagingStore
from backend.app.open_matchday_collector import (
    OpenMatchdayClient,
    OpenMatchdayError,
    TOP_SEVEN_LEAGUES,
    collect_top_seven,
    resolve_league,
    validate_season_code,
)


RESULTS = (
    "date,home,away,ft_home,ft_away,ht_home,ht_away,home_shots,away_shots\n"
    "2026-08-15,Alpha FC,Beta FC,2,1,1,0,10,7\n"
)
FIXTURES = "date,home,away\n2026-12-05,Alpha FC,Beta FC\n"
GOALS = "date,home,away,minute,scorer\n2026-08-15,Alpha FC,Beta FC,32,Player One\n"


def test_top_seven_competitions_are_exact_and_have_distinct_codes():
    assert [league.code for league in TOP_SEVEN_LEAGUES] == [
        "ENG1", "ESP1", "GER1", "ITA1", "FRA1", "NED1", "POR1"
    ]
    assert [league.name for league in TOP_SEVEN_LEAGUES] == [
        "Premier League", "La Liga", "Bundesliga", "Serie A",
        "Ligue 1", "Eredivisie", "Primeira Liga"
    ]
    assert resolve_league("fra1").folder == "FRA_1_ligue-1"


def test_season_code_validation():
    assert validate_season_code("2627") == "2627"
    with pytest.raises(ValueError):
        validate_season_code("../2627")
    with pytest.raises(ValueError):
        validate_season_code("2527")


def test_collect_top_seven_stores_source_rows_and_empty_values_as_null(tmp_path):
    requested = []

    def handler(request):
        requested.append(request.url.path)
        if request.url.path.endswith("/results_2627.csv"):
            return httpx.Response(200, text=RESULTS)
        if request.url.path.endswith("/fixtures_2627.csv"):
            return httpx.Response(200, text=FIXTURES)
        if request.url.path.endswith("/goals_2627.csv"):
            return httpx.Response(200, text=GOALS)
        return httpx.Response(404)

    client = OpenMatchdayClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "top-seven.sqlite3")
    try:
        reports = collect_top_seven(client, store, season_code="2627")
    finally:
        client.close()

    assert len(reports) == 7
    assert {report.league_code for report in reports} == {
        "ENG1", "ESP1", "GER1", "ITA1", "FRA1", "NED1", "POR1"
    }
    assert len(requested) == 21
    assert all(report.rows_by_dataset == {"results": 1, "fixtures": 1, "goals": 1}
               for report in reports)
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT dataset, external_id, payload_json, license_id, attribution "
            "FROM raw_observations WHERE source='open_matchday' AND dataset='results'"
        ).fetchall()
    assert len(rows) == 7
    assert len({row["external_id"] for row in rows}) == 7
    assert all(row["license_id"] == "OPEN-MATCHDAY-NONCOMMERCIAL-COMPILATION-TERMS"
               for row in rows)
    assert all("non-commercial" in row["attribution"] for row in rows)
    assert '"ht_home":"1"' in rows[0]["payload_json"]
    assert '"home_shots":"10"' in rows[0]["payload_json"]


def test_optional_absent_goal_file_is_recorded_as_unpublished(tmp_path):
    def handler(request):
        if request.url.path.endswith("/results_2627.csv"):
            return httpx.Response(200, text=RESULTS)
        if request.url.path.endswith("/fixtures_2627.csv"):
            return httpx.Response(200, text=FIXTURES)
        if request.url.path.endswith("/goals_2627.csv"):
            return httpx.Response(404)
        return httpx.Response(404)

    client = OpenMatchdayClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "top-seven.sqlite3")
    try:
        reports = collect_top_seven(
            client, store, season_code="2627", league_codes=("NED1",)
        )
    finally:
        client.close()
    assert reports[0].rows_by_dataset["goals"] == 0
    with store._connect() as conn:
        row = conn.execute(
            "SELECT payload_json FROM raw_observations "
            "WHERE dataset='file_manifests' AND external_id='NED1:2627:goals'"
        ).fetchone()
    assert row is not None
    assert '"published":false' in row["payload_json"]


def test_malformed_csv_and_rate_limit_stop_collection():
    def malformed(request):
        return httpx.Response(200, text="bad,header\nx,y\n")

    client = OpenMatchdayClient(
        transport=httpx.MockTransport(malformed),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(OpenMatchdayError, match="colonnes manquantes"):
            client.fetch_csv(resolve_league("ENG1"), "2627", "results")
    finally:
        client.close()

    limited = OpenMatchdayClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(429)),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(OpenMatchdayError, match="429"):
            limited.fetch_csv(resolve_league("ENG1"), "2627", "results")
    finally:
        limited.close()



def test_postponed_fixture_keeps_source_identity_when_date_changes():
    from backend.app.open_matchday_collector import _stable_match_id

    league = resolve_league("ENG1")
    original = {
        "date": "2026-12-05",
        "home": "Alpha FC",
        "away": "Beta FC",
    }
    rescheduled = {
        "date": "2026-12-12",
        "home": "Alpha FC",
        "away": "Beta FC",
    }
    assert _stable_match_id(league, "2627", original) == _stable_match_id(
        league, "2627", rescheduled
    )


def test_results_manifest_lists_the_current_source_snapshot_ids(tmp_path):
    def handler(request):
        if request.url.path.endswith("/results_2627.csv"):
            return httpx.Response(200, text=RESULTS)
        if request.url.path.endswith("/fixtures_2627.csv"):
            return httpx.Response(200, text=FIXTURES)
        if request.url.path.endswith("/goals_2627.csv"):
            return httpx.Response(200, text=GOALS)
        return httpx.Response(404)

    client = OpenMatchdayClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "top-seven.sqlite3")
    try:
        collect_top_seven(
            client, store, season_code="2627", league_codes=("ENG1",)
        )
    finally:
        client.close()

    with store._connect() as conn:
        manifest = conn.execute(
            "SELECT payload_json FROM raw_observations "
            "WHERE dataset='file_manifests' "
            "AND external_id='ENG1:2627:results'"
        ).fetchone()
    import json
    payload = json.loads(manifest["payload_json"])
    assert payload["match_count"] == 1
    assert payload["external_ids"] == [
        _expected_source_match_id()
    ]


def _expected_source_match_id():
    from backend.app.open_matchday_collector import _stable_match_id
    return _stable_match_id(
        resolve_league("ENG1"),
        "2627",
        {"date": "2026-08-15", "home": "Alpha FC", "away": "Beta FC"},
    )
