from datetime import date

from backend.app import football_data_org_provider as provider


def test_fetch_matches_splits_periods_into_at_most_ten_days(monkeypatch):
    calls = []

    def fake_request(resource, params, **kwargs):
        calls.append((resource, dict(params)))
        return {"matches": []}

    monkeypatch.setattr(provider, "_request_json", fake_request)

    result = provider.fetch_matches(date(2026, 1, 1), date(2026, 1, 21))

    assert calls == [
        ("matches", {"dateFrom": "2026-01-01", "dateTo": "2026-01-11"}),
        ("matches", {"dateFrom": "2026-01-11", "dateTo": "2026-01-21"}),
        ("matches", {"dateFrom": "2026-01-21", "dateTo": "2026-01-22"}),
    ]
    assert result["window_start"] == "2026-01-01"
    assert result["window_end"] == "2026-01-21"
