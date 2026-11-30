from datetime import date, timedelta
from backend.app import football_data_org_provider as provider
from backend.app.football_data_org_provider import normalize_match


def test_normalize_scheduled_match_has_no_final_score():
    row = normalize_match({
        "id": 99, "utcDate": "2026-11-01T16:00:00Z", "status": "SCHEDULED",
        "competition": {"name": "Premier League", "code": "PL"},
        "area": {"name": "England", "code": "ENG"},
        "homeTeam": {"name": "Arsenal"}, "awayTeam": {"name": "Chelsea"},
        "score": {"fullTime": {"home": None, "away": None}},
    })
    assert row is not None
    assert row["id"] == "football-data-org:99"
    assert row["home_score"] is None and row["away_score"] is None
    assert row["data_source"] == "football-data.org"


def test_normalize_finished_match_keeps_final_score_only():
    row = normalize_match({
        "id": 100, "utcDate": "2026-10-20T18:00:00Z", "status": "FINISHED",
        "competition": {"name": "Bundesliga", "code": "BL1"},
        "area": {"name": "Germany", "code": "DEU"},
        "homeTeam": {"name": "Bayern München"}, "awayTeam": {"name": "Dortmund"},
        "score": {"halfTime": {"home": 1, "away": 0}, "fullTime": {"home": 2, "away": 1}},
    })
    assert row["home_score"] == 2 and row["away_score"] == 1
    assert row["kickoff"].endswith("+00:00")


def test_normalize_rejects_malformed_match():
    assert normalize_match({"id": None}) is None


def test_fetch_matches_uses_exclusive_date_to_correctly(monkeypatch):
    seen = {}
    def fake_request(resource, params=None, *, ttl_seconds=provider.CACHE_TTL_SECONDS):
        seen.update(resource=resource, params=params)
        return {"matches": []}
    monkeypatch.setattr(provider, "_request_json", fake_request)
    result = provider.fetch_matches(date(2026, 11, 1), date(2026, 11, 1))
    assert seen["resource"] == "matches"
    assert seen["params"]["dateFrom"] == "2026-11-01"
    assert seen["params"]["dateTo"] == "2026-11-02"
    assert result["raw_matches_received"] == 0
