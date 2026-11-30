from datetime import date, datetime, timedelta, timezone

from backend.app import api_football_provider as api_provider
from backend.app import espn_provider


def _api_record(day: date, *, status: str, home_score=None, away_score=None, fixture_id=123):
    kickoff = datetime(day.year, day.month, day.day, 15, 0, tzinfo=timezone.utc)
    return {
        "fixture": {
            "id": fixture_id,
            "timestamp": int(kickoff.timestamp()),
            "status": {"short": status, "long": status},
        },
        "league": {"id": 39, "name": "Premier League", "country": "England"},
        "teams": {"home": {"id": 1, "name": "Arsenal"}, "away": {"id": 2, "name": "Chelsea"}},
        "goals": {"home": home_score, "away": away_score},
    }


def test_recent_results_bypass_cache_and_only_keep_final_scored_fixtures(monkeypatch):
    today = datetime.now(api_provider.PARIS).date()
    first_day = today - timedelta(days=2)
    calls = []

    monkeypatch.setattr(api_provider, "_api_key", lambda: "test-key")
    monkeypatch.setattr(api_provider, "_today_attempt_count", lambda: 0)

    def fake_request_window(start, end, key, *, force_refresh=False):
        calls.append((start, end, key, force_refresh))
        if start == first_day:
            records = [
                _api_record(start, status="FT", home_score=2, away_score=1, fixture_id=100),
                _api_record(start, status="NS", home_score=None, away_score=None, fixture_id=101),
            ]
        else:
            records = [
                _api_record(start, status="PEN", home_score=0, away_score=0, fixture_id=200)
            ]
        return ({"response": records, "paging": {"total": 1}}, 80, 8, False)

    monkeypatch.setattr(api_provider, "_request_window", fake_request_window)
    result = api_provider.fetch_api_football_results(days_back=2)

    assert len(calls) == 2
    assert all(call[0] == call[1] and call[2] == "test-key" and call[3] is True for call in calls)
    assert result["status"] == "ok"
    assert result["days_processed"] == 2
    assert result["final_results_found"] == 2
    assert result["skipped_non_final"] == 1
    assert {row["fixture_status"] for row in result["items"]} == {"FT", "PEN"}
    assert result["network_requests_made"] == 2


def test_normalize_fixture_exposes_upstream_status():
    today = datetime.now(api_provider.PARIS).date()
    record = _api_record(today, status="FT", home_score=1, away_score=0)
    row, reason = api_provider.normalize_fixture(record, today, today)
    assert reason is None
    assert row["fixture_status"] == "FT"


def _espn_event(kickoff, *, state, completed, home_score="0", away_score="0"):
    return {
        "id": "future-score-test",
        "date": kickoff.isoformat(),
        "competitions": [{
            "competitors": [
                {"homeAway": "home", "team": {"displayName": "Dundee United"}, "score": home_score},
                {"homeAway": "away", "team": {"displayName": "Hearts"}, "score": away_score},
            ]
        }],
        "status": {"type": {"state": state, "completed": completed}},
    }


def test_espn_never_assigns_scores_to_future_kickoff_even_if_marked_completed():
    kickoff = datetime.now(timezone.utc) + timedelta(days=1)
    day = kickoff.date()
    row = espn_provider._normalize_event(
        _espn_event(kickoff, state="post", completed=True),
        "sco.1", "Test Competition", day, day
    )
    assert row is not None
    assert row["home_score"] is None
    assert row["away_score"] is None


def test_espn_keeps_scores_for_past_completed_fixture():
    kickoff = datetime.now(timezone.utc) - timedelta(days=2)
    day = kickoff.date()
    row = espn_provider._normalize_event(
        _espn_event(kickoff, state="post", completed=True, home_score="2", away_score="1"),
        "sco.1", "Test Competition", day, day
    )
    assert row is not None
    assert row["home_score"] == 2
    assert row["away_score"] == 1


def test_recent_results_skips_unavailable_date_and_continues(monkeypatch):
    today = datetime.now(api_provider.PARIS).date()
    unavailable_day = today - timedelta(days=2)
    available_day = today - timedelta(days=1)
    calls = []
    attempt_counts = iter([0, 2])

    monkeypatch.setattr(api_provider, "_api_key", lambda: "test-key")
    monkeypatch.setattr(
        api_provider, "_today_attempt_count",
        lambda: next(attempt_counts)
    )

    def fake_request_window(start, end, key, *, force_refresh=False):
        calls.append(start)

        assert start == end
        assert key == "test-key"
        assert force_refresh is True

        if start == unavailable_day:
            raise api_provider.ApiFootballDateUnavailable(
                "Date non accessible avec le forfait gratuit"
            )

        return (
            {
                "response": [
                    _api_record(
                        start,
                        status="FT",
                        home_score=2,
                        away_score=0,
                        fixture_id=9876,
                    )
                ]
            },
            98,
            8,
            False,
        )

    monkeypatch.setattr(
        api_provider, "_request_window", fake_request_window
    )

    result = api_provider.fetch_api_football_results(days_back=2)

    assert calls == [unavailable_day, available_day]
    assert result["status"] == "ok"
    assert result["days_requested"] == 2
    assert result["days_processed"] == 1
    assert result["network_requests_made"] == 2
    assert result["final_results_found"] == 1
    assert len(result["failures"]) == 1
    assert unavailable_day.isoformat() in result["failures"][0]
    assert result["items"][0]["home_score"] == 2
    assert result["items"][0]["away_score"] == 0
def test_espn_does_not_expose_partial_scores_during_live_match():
    kickoff = datetime.now(timezone.utc) - timedelta(minutes=30)
    day = kickoff.date()

    row = espn_provider._normalize_event(
        _espn_event(
            kickoff,
            state="in",
            completed=False,
            home_score="2",
            away_score="1",
        ),
        "sco.1",
        "Test Competition",
        day,
        day,
    )

    assert row is not None
    assert row["espn_status"] == "in"
    assert row["espn_completed"] is False
    assert row["home_score"] is None
    assert row["away_score"] is None


def test_espn_post_without_completed_confirmation_does_not_expose_scores():
    kickoff = datetime.now(timezone.utc) - timedelta(hours=2)
    day = kickoff.date()

    row = espn_provider._normalize_event(
        _espn_event(
            kickoff,
            state="post",
            completed=False,
            home_score="2",
            away_score="1",
        ),
        "sco.1",
        "Test Competition",
        day,
        day,
    )

    assert row is not None
    assert row["espn_status"] == "post"
    assert row["espn_completed"] is False
    assert row["home_score"] is None
    assert row["away_score"] is None


def test_espn_final_completed_match_preserves_status_and_scores():
    kickoff = datetime.now(timezone.utc) - timedelta(hours=2)
    day = kickoff.date()

    row = espn_provider._normalize_event(
        _espn_event(
            kickoff,
            state="post",
            completed=True,
            home_score="2",
            away_score="1",
        ),
        "sco.1",
        "Test Competition",
        day,
        day,
    )

    assert row is not None
    assert row["espn_status"] == "post"
    assert row["espn_completed"] is True
    assert row["home_score"] == 2
    assert row["away_score"] == 1
