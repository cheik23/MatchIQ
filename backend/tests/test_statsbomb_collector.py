from __future__ import annotations

import httpx
import pytest

from backend.app.collection_engine import StagingStore
from backend.app.statsbomb_collector import (
    StatsBombFileNotFound,
    StatsBombOpenDataClient,
    StatsBombOpenDataError,
    collect_competition_season,
)


def test_statsbomb_client_fetches_catalogue_and_event_files():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/competitions.json"):
            return httpx.Response(200, json=[
                {"competition_id": 2, "season_id": 27, "competition_name": "Premier League"}
            ])
        if request.url.path.endswith("/matches/2/27.json"):
            return httpx.Response(200, json=[{"match_id": 100, "home_score": 1, "away_score": 0}])
        if request.url.path.endswith("/events/100.json"):
            return httpx.Response(200, json=[{"id": "event-1", "type": {"name": "Shot"}}])
        if request.url.path.endswith("/lineups/100.json"):
            return httpx.Response(200, json=[{"team_id": 1, "lineup": []}])
        return httpx.Response(404)

    client = StatsBombOpenDataClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        catalogue = client.fetch_competitions()
        matches = client.fetch_matches(2, 27)
        events = client.fetch_events(100)
        lineups = client.fetch_lineups(100)
    finally:
        client.close()

    assert catalogue[0]["competition_name"] == "Premier League"
    assert matches[0]["match_id"] == 100
    assert events[0]["id"] == "event-1"
    assert lineups[0]["team_id"] == 1
    assert [path.rsplit("/data/", 1)[-1] for path in calls] == [
        "competitions.json",
        "matches/2/27.json",
        "events/100.json",
        "lineups/100.json",
    ]


def test_statsbomb_optional_360_returns_none_only_for_404():
    def handler(request):
        if request.url.path.endswith("/three-sixty/999.json"):
            return httpx.Response(404)
        return httpx.Response(200, json={"not": "a list"})

    client = StatsBombOpenDataClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        assert client.fetch_three_sixty(999) is None
        with pytest.raises(StatsBombOpenDataError, match="liste"):
            client.fetch_three_sixty(100)
    finally:
        client.close()


def test_statsbomb_missing_required_file_fails_without_fabricating_data():
    client = StatsBombOpenDataClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(StatsBombFileNotFound):
            client.fetch_events(123)
    finally:
        client.close()


def test_statsbomb_client_rejects_traversal_and_invalid_ids():
    client = StatsBombOpenDataClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=[])),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(ValueError, match="Chemin"):
            client._fetch_json("../secret.json")
        with pytest.raises(ValueError):
            client.fetch_matches("../2", 27)
    finally:
        client.close()


class FakeStatsBombClient:
    def fetch_competitions(self):
        return [{"competition_id": 2, "season_id": 27, "competition_name": "Premier League"}]

    def fetch_matches(self, competition_id, season_id):
        return [{
            "match_id": 100,
            "match_date": "2026-08-15",
            "home_score": 1,
            "away_score": 0,
        }]

    def fetch_events(self, match_id):
        return [{"id": "event-1", "match_id": match_id, "type": "Shot"}]

    def fetch_lineups(self, match_id):
        return [{"team_id": 1, "team_name": "Alpha", "lineup": []}]

    def fetch_three_sixty(self, match_id):
        return [{"event_uuid": "event-1", "freeze_frame": []}]


def test_statsbomb_collection_stores_raw_events_lineups_and_attribution(tmp_path):
    store = StagingStore(tmp_path / "staging.sqlite3")
    report = collect_competition_season(
        FakeStatsBombClient(),
        store,
        competition_id=2,
        season_id=27,
        include_three_sixty=True,
    )

    assert report.matches_seen == 1
    assert report.events_downloaded == 1
    assert report.lineups_downloaded == 1
    assert report.three_sixty_downloaded == 1
    assert report.observations_inserted == 5
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT dataset, license_id, attribution FROM raw_observations ORDER BY dataset"
        ).fetchall()
    assert {row["dataset"] for row in rows} == {
        "competitions", "matches", "events", "lineups", "three_sixty"
    }
    assert all(row["license_id"] == "STATSBOMB-OPEN-DATA-TERMS" for row in rows)
    assert all("StatsBomb" in row["attribution"] for row in rows)
