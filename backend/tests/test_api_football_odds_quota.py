import json
import urllib.request

from backend.app import api_football_provider


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({
            "errors": [],
            "response": {"requests": {"current": 12, "limit_day": 100}},
        }).encode()


def test_quota_remaining_uses_status_without_printing_key(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["timeout"] = timeout
        seen["key"] = request.get_header("X-apisports-key")
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert api_football_provider._quota_remaining("test-secret") == 88
    assert seen["url"].endswith("/status")
    assert seen["key"] == "test-secret"
