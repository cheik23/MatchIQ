from datetime import datetime, timedelta

from backend.app import api_football_provider as provider


def test_fetch_api_football_fixtures_can_target_one_future_date(monkeypatch):
    target = (datetime.now(provider.PARIS).date() + timedelta(days=7)).isoformat()
    calls = []

    monkeypatch.setattr(provider, "_api_key", lambda: "test-key")
    monkeypatch.setattr(provider, "_today_attempt_count", lambda: 0)

    def fake_request_window(day_from, day_to, key):
        calls.append((day_from.isoformat(), day_to.isoformat(), key))
        return ({"response": [], "paging": {"total": 1}}, 90, 8, False)

    monkeypatch.setattr(provider, "_request_window", fake_request_window)
    result = provider.fetch_api_football_fixtures(days_ahead=1, start_date=target)

    assert calls == [(target, target, "test-key")]
    assert result["window_start"] == target
    assert result["window_end"] == target
    assert result["days_requested"] == 1
    assert result["network_requests_made"] == 1
