import json
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.app import strikerapi_provider as provider


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()
        self.status = 200
        self.headers = {
            "X-Credits-Used": "1",
            "X-Credits-Remaining": "499",
        }

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_call_tool_unwraps_real_response_envelope(monkeypatch, tmp_path):
    monkeypatch.setattr(provider, "KEY_PATH", tmp_path / "unused")
    monkeypatch.setenv("STRIKERAPI_KEY", "test-only-key")

    fake = FakeResponse({
        "data": {
            "season": 2025,
            "teams": [{"team_id": "359", "name": "Arsenal"}],
        }
    })

    with patch.object(provider.urllib.request, "urlopen", return_value=fake):
        data, metadata = provider.call_tool("list_teams", {"season": 2025})

    assert data["season"] == 2025
    assert data["teams"][0]["name"] == "Arsenal"
    assert metadata["credits_used"] == 1
    assert metadata["credits_remaining"] == 499


def test_unknown_endpoint_is_rejected_before_network(monkeypatch):
    monkeypatch.setenv("STRIKERAPI_KEY", "test-only-key")

    with patch.object(provider.urllib.request, "urlopen") as mocked:
        with pytest.raises(provider.StrikerAPIError):
            provider.call_tool("arbitrary_endpoint", {})

    mocked.assert_not_called()


def test_missing_key_is_reported_without_network(monkeypatch, tmp_path):
    monkeypatch.delenv("STRIKERAPI_KEY", raising=False)
    monkeypatch.delenv("STRIKER_API_KEY", raising=False)
    monkeypatch.setattr(provider, "KEY_PATH", tmp_path / "missing-key")

    with pytest.raises(provider.StrikerAPIError):
        provider.call_tool("list_teams", {})


def test_expensive_endpoints_have_explicit_credit_estimates():
    assert provider.estimated_credits("list_teams", {}) == 1
    assert provider.estimated_credits("get_schedule", {"days": 7}) == 2
    assert provider.estimated_credits("get_odds", {"game_id": "123"}) == 5
    assert provider.estimated_credits("get_odds", {"date": "2026-10-29"}) == 10
    assert provider.estimated_credits("get_player_props", {"game_id": "123"}) == 10



def test_official_documented_environment_variable_is_supported(monkeypatch, tmp_path):
    monkeypatch.delenv("STRIKERAPI_KEY", raising=False)
    monkeypatch.delenv("STRIKER_API_KEY", raising=False)
    monkeypatch.setenv("STRIKERAPI_API_KEY", "documented-test-key")
    monkeypatch.setattr(provider, "KEY_PATH", tmp_path / "missing-key")
    assert provider.is_configured() is True
    assert provider._api_key() == "documented-test-key"

def test_http_error_preserves_credit_headers(monkeypatch, tmp_path):
    from email.message import Message
    import urllib.error

    monkeypatch.setenv("STRIKERAPI_KEY", "test-only-key")
    monkeypatch.setattr(provider, "KEY_PATH", tmp_path / "unused")
    headers = Message()
    headers["X-Credits-Used"] = "3"
    headers["X-Credits-Remaining"] = "481"
    error = urllib.error.HTTPError(
        "https://example.invalid/get_odds", 422, "invalid request", headers,
        __import__("io").BytesIO(b'{"detail":"invalid game id"}'),
    )

    with patch.object(provider.urllib.request, "urlopen", side_effect=error):
        with pytest.raises(provider.StrikerAPIError) as caught:
            provider.call_tool("get_odds", {"game_id": "invalid"})

    assert caught.value.metadata == {
        "http_status": 422,
        "credits_used": 3,
        "credits_remaining": 481,
    }


def test_http_error_without_credit_headers_keeps_empty_credit_metadata(monkeypatch, tmp_path):
    import urllib.error

    monkeypatch.setenv("STRIKERAPI_KEY", "test-only-key")
    monkeypatch.setattr(provider, "KEY_PATH", tmp_path / "unused")
    error = urllib.error.HTTPError(
        "https://example.invalid/get_odds", 401, "unauthorized", {},
        __import__("io").BytesIO(b"{}"),
    )

    with patch.object(provider.urllib.request, "urlopen", side_effect=error):
        with pytest.raises(provider.StrikerAPIError) as caught:
            provider.call_tool("get_odds", {"game_id": "123"})

    assert caught.value.metadata["http_status"] == 401
    assert caught.value.metadata["credits_used"] is None
    assert caught.value.metadata["credits_remaining"] is None

