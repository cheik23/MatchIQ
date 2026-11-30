from datetime import timedelta

from backend.app import espn_provider


def test_espn_requested_window_is_capped_at_30_days(monkeypatch):
    calls = []

    def fake_fetch_one(code, label, start_day, end_day):
        calls.append((start_day, end_day))
        return [], None

    monkeypatch.setattr(
        espn_provider, "_fetch_one_league", fake_fetch_one
    )

    result = espn_provider.fetch_espn_fixtures(days_ahead=90)

    start_day = espn_provider.datetime.now(
        espn_provider.timezone.utc
    ).date()
    assert result["window_start"] == start_day.isoformat()
    assert result["window_end"] == (
        start_day + timedelta(days=29)
    ).isoformat()
    assert len(calls) == len(espn_provider.ESPN_LEAGUES)
    assert result["competitions_requested"] == len(
        espn_provider.ESPN_LEAGUES
    )


def test_espn_catalog_includes_additional_competitions():
    expected = {
        "eng.2",
        "esp.2",
        "ger.2",
        "ita.2",
        "fra.2",
        "uefa.europa",
        "uefa.europa.conf",
        "ned.1",
        "por.1",
        "bel.1",
        "sco.1",
        "tur.1",
    }

    assert expected.issubset(espn_provider.ESPN_LEAGUES.keys())


def test_espn_window_never_exceeds_one_day_when_requested():
    captured = []

    def fake_fetch_one(code, label, start_day, end_day):
        captured.append((start_day, end_day))
        return [], None

    espn_provider  # garantit que le module est chargé
    from unittest.mock import patch

    with patch.object(
        espn_provider, "_fetch_one_league", side_effect=fake_fetch_one
    ):
        result = espn_provider.fetch_espn_fixtures(days_ahead=1)

    assert result["window_start"] == result["window_end"]
    assert captured
    assert all(start == end for start, end in captured)
