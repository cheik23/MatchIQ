from __future__ import annotations

import httpx
import pytest

from backend.app.collection_engine import StagingStore
from backend.app.wyscout_open_data_collector import (
    WyscoutMatch,
    WyscoutOpenDataClient,
    WyscoutOpenDataError,
    collect_wyscout_open_data,
    league_for_match,
    parse_match_index,
)


INDEX = """| ID | Label | Date | Source file |
|----|-------|------|-------------|
|[1001](files/1001.json)|Arsenal - Chelsea, 2 - 1|August 12, 2017|matches_England.json|
|[1002](files/1002.json)|Lyon - Nice, 1 - 0|August 13, 2017|matches_France.json|
|[1003](files/1003.json)|Ajax - PSV, 2 - 2|August 14, 2017|matches_Eredivisie.json|
"""
EVENTS = {
    "events": [
        {
            "id": 10,
            "eventName": "Pass",
            "subEventName": "Simple pass",
            "playerId": 20,
            "teamId": 30,
            "matchId": 1001,
            "positions": [{"x": 50, "y": 48}, {"x": 60, "y": 42}],
            "eventSec": 1.2,
            "matchPeriod": "1H",
            "tags": [{"id": 1801}],
        }
    ]
}


def test_index_parser_and_five_supported_top_league_mappings():
    markdown = INDEX.replace(
        "|[1003](files/1003.json)|Ajax - PSV, 2 - 2|August 14, 2017|matches_Eredivisie.json|",
        "|[1003](files/1003.json)|Ajax - PSV, 2 - 2|August 14, 2017|matches_Eredivisie.json|"
    )
    matches = parse_match_index(markdown)
    assert [entry.match_id for entry in matches] == [1001, 1002, 1003]
    assert league_for_match(matches[0]) == "ENG1"
    assert league_for_match(matches[1]) == "FRA1"
    assert league_for_match(matches[2]) is None


def test_index_rejects_duplicate_ids_and_unsafe_paths():
    duplicate = INDEX + "|[1001](files/1001.json)|Dup|date|matches_England.json|\n"
    with pytest.raises(WyscoutOpenDataError, match="dupliqué"):
        parse_match_index(duplicate)
    unsafe = INDEX.replace("files/1001.json", "../1001.json")
    with pytest.raises(WyscoutOpenDataError, match="Chemin"):
        parse_match_index(unsafe)


def test_event_client_fetches_the_validated_match_event_shape():
    def handler(request):
        if request.url.path.endswith("/processed-v2/README.md"):
            return httpx.Response(200, text=INDEX)
        if request.url.path.endswith("/processed-v2/files/1001.json"):
            return httpx.Response(200, json=EVENTS)
        return httpx.Response(404)

    client = WyscoutOpenDataClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        matches = client.fetch_index()
        assert client.fetch_events(matches[0]) == EVENTS["events"]
    finally:
        client.close()


def test_event_client_rejects_malformed_payload_and_rate_limit():
    def malformed(request):
        if request.url.path.endswith("/processed-v2/README.md"):
            return httpx.Response(200, text=INDEX)
        return httpx.Response(200, json={"wrong": []})

    client = WyscoutOpenDataClient(
        transport=httpx.MockTransport(malformed),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        match = client.fetch_index()[0]
        with pytest.raises(WyscoutOpenDataError, match="events"):
            client.fetch_events(match)
    finally:
        client.close()

    limited = WyscoutOpenDataClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(429)),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    try:
        with pytest.raises(WyscoutOpenDataError, match="429"):
            limited.fetch_index()
    finally:
        limited.close()


def test_wyscout_collector_filters_league_and_incrementally_skips_existing(tmp_path):
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/processed-v2/README.md"):
            return httpx.Response(200, text=INDEX)
        if request.url.path.endswith("/processed-v2/files/1001.json"):
            return httpx.Response(200, json=EVENTS)
        return httpx.Response(404)

    client = WyscoutOpenDataClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "wyscout.sqlite3")
    try:
        first = collect_wyscout_open_data(
            client, store, league_codes=("ENG1",), include_metadata=False
        )
        second = collect_wyscout_open_data(
            client, store, league_codes=("ENG1",), include_metadata=False
        )
    finally:
        client.close()

    assert first.matches_available == 3
    assert first.matches_selected == 1
    assert first.events_downloaded == 1
    assert first.event_rows == 1
    assert second.events_downloaded == 0
    assert second.skipped_existing == 1
    assert requests.count("/koenvo/wyscout-soccer-match-event-dataset/main/processed-v2/files/1001.json") == 1
    with store._connect() as conn:
        row = conn.execute(
            "SELECT license_id, attribution, payload_json FROM raw_observations "
            "WHERE source='wyscout_open_data' AND dataset='events'"
        ).fetchone()
    assert row["license_id"] == "CC-BY-4.0"
    assert "Pappalardo" in row["attribution"]
    assert '"playerId":20' in row["payload_json"]


def test_specific_wyscout_match_is_validated(tmp_path):
    client = WyscoutOpenDataClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text=INDEX)
            if request.url.path.endswith("/processed-v2/README.md")
            else httpx.Response(404)
        ),
        clock=lambda: 100.0,
        sleep=lambda _delay: None,
    )
    store = StagingStore(tmp_path / "wyscout.sqlite3")
    try:
        with pytest.raises(WyscoutOpenDataError, match="absent"):
            collect_wyscout_open_data(
                client, store, match_id=9999, include_metadata=False
            )
    finally:
        client.close()
