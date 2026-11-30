from __future__ import annotations

import httpx
import pytest

from backend.app.collection_engine import StagingStore
from backend.app.football_data_collector import (
    FootballDataClient,
    FootballDataError,
    TOP_SEVEN,
    collect_league_season,
    resolve_league,
    season_codes_between,
    validate_season_code,
)


CSV = (
    "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,HTHG,HTAG,HTR,"
    "HS,AS,HST,AST,HC,AC,HY,AY,HR,AR,B365H,B365D,B365A,B365CH,PSH,PSD,PSA\n"
    "E0,15/08/26,15:00,Arsenal,Chelsea,2,1,H,1,0,H,14,9,7,3,6,2,1,2,0,0,1.8,3.5,4.2,1.75,1.82,3.6,4.3\n"
)


def test_seven_leagues_and_archive_season_generation():
    assert [league.code for league in TOP_SEVEN] == [
        "E0", "SP1", "D1", "I1", "F1", "N1", "P1"
    ]
    assert [league.label for league in TOP_SEVEN] == [
        "Premier League", "La Liga", "Bundesliga", "Serie A",
        "Ligue 1", "Eredivisie", "Primeira Liga"
    ]
    assert validate_season_code("2627") == "2627"
    assert season_codes_between(2025, 2026) == ("2526", "2627")
    assert resolve_league("e0").label == "Premier League"
    with pytest.raises(ValueError):
        validate_season_code("2527")


def test_collect_preserves_all_raw_stats_odds_and_source_provenance(tmp_path):
    def handler(request):
        assert request.url == "https://www.football-data.co.uk/mmz4281/2627/E0.csv"
        return httpx.Response(200, content=CSV.encode("utf-8"))

    client = FootballDataClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "football-data.sqlite3")
    try:
        report = collect_league_season(
            client, store, league_code="E0", season_code="2627"
        )
    finally:
        client.close()

    assert report.published is True
    assert report.rows_seen == 1
    assert "B365H" in report.odds_columns_present
    assert "B365CH" in report.odds_columns_present
    assert "HS" in report.statistics_columns_present
    assert report.statistics_columns_present
    with store._connect() as conn:
        row = conn.execute(
            "SELECT payload_json, license_id, attribution FROM raw_observations "
            "WHERE dataset='historical_results_odds'"
        ).fetchone()
        manifest = conn.execute(
            "SELECT payload_json FROM raw_observations WHERE dataset='file_manifests'"
        ).fetchone()
    assert row["license_id"] == "FOOTBALL-DATA-PERSONAL-NONCOMMERCIAL-TERMS-REVIEW_REQUIRED"
    assert "non-commercial" in row["attribution"]
    assert '"date_iso":"2026-08-15"' in row["payload_json"]
    assert '"B365H":"1.8"' in row["payload_json"]
    assert '"B365CH":"1.75"' in row["payload_json"]
    assert '"published":true' in manifest["payload_json"]


def test_missing_season_is_audited_as_unpublished_not_fabricated(tmp_path):
    client = FootballDataClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "football-data.sqlite3")
    try:
        report = collect_league_season(
            client, store, league_code="P1", season_code="9394"
        )
    finally:
        client.close()
    assert report.published is False
    assert report.rows_seen == 0
    assert report.observations_inserted == 1
    with store._connect() as conn:
        run = conn.execute("SELECT status FROM collection_runs").fetchone()
        manifest = conn.execute(
            "SELECT payload_json FROM raw_observations WHERE dataset='file_manifests'"
        ).fetchone()
    assert run["status"] == "partial"
    assert '"published":false' in manifest["payload_json"]


def test_rate_limit_and_bad_schema_stop_without_fake_records():
    limited = FootballDataClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(429)),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(FootballDataError, match="429"):
            limited.fetch_season(resolve_league("E0"), "2627")
    finally:
        limited.close()

    malformed = FootballDataClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, text="wrong,header\nx,y\n")
        ),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(FootballDataError, match="colonnes manquantes"):
            malformed.fetch_season(resolve_league("E0"), "2627")
    finally:
        malformed.close()
