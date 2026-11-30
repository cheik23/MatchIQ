from unittest.mock import patch

import pytest

from backend.app import kickoffapi_provider as provider


def test_fetch_lineups_uses_v2_fixture_endpoint():
    payload = {
        "data": [
            {"team": {"id": "tm_home"}, "formation": "4-3-3"},
            {"team": {"id": "tm_away"}, "formation": "4-2-3-1"},
            None,
        ],
        "meta": {"source": "owned", "count": 2},
    }

    with patch.object(
        provider, "request",
        return_value=(payload, {"http_status": 200}),
    ) as mocked:
        rows, metadata = provider.fetch_lineups("fx_test777")

    mocked.assert_called_once_with("fixtures/fx_test777/lineups")
    assert len(rows) == 2
    assert rows[0]["formation"] == "4-3-3"
    assert metadata["api_meta"]["source"] == "owned"
    assert metadata["fixture_id"] == "fx_test777"


def test_fetch_team_statistics_uses_v2_fixture_endpoint():
    payload = {
        "data": [
            {
                "team": {"id": "tm_home", "name": "Paris FC"},
                "statistics": [{"type": "Ball Possession", "value": "58%"}],
            },
        ],
        "meta": {"source": "owned", "count": 1},
    }

    with patch.object(
        provider, "request",
        return_value=(payload, {"http_status": 200}),
    ) as mocked:
        rows, metadata = provider.fetch_team_statistics("fx_test777")

    mocked.assert_called_once_with("fixtures/fx_test777/statistics")
    assert len(rows) == 1
    assert rows[0]["statistics"][0]["value"] == "58%"
    assert metadata["api_meta"]["source"] == "owned"


@pytest.mark.parametrize("function", [
    provider.fetch_lineups,
    provider.fetch_team_statistics,
])
def test_fixture_detail_functions_reject_empty_id(function):
    with pytest.raises(provider.KickoffAPIError):
        function("")


@pytest.mark.parametrize("function", [
    provider.fetch_lineups,
    provider.fetch_team_statistics,
])
def test_fixture_detail_functions_reject_invalid_response(function):
    with patch.object(provider, "request", return_value=(
        {"data": None, "meta": {}}, {"http_status": 200}
    )):
        with pytest.raises(provider.KickoffAPIError):
            function("fx_test777")
