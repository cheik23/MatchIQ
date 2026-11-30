from datetime import date

from backend.app.matchiq_orchestrator import (
    SourceAdapter,
    collect_from_adapters,
    build_default_adapters,
)


def test_provider_failure_does_not_stop_other_sources():
    adapters = [
        SourceAdapter(
            name="espn",
            fetch=lambda: {
                "items": [{"id": "espn:1", "home_team": "A"}],
                "failures": [],
            },
        ),
        SourceAdapter(
            name="api_football",
            fetch=lambda: (_ for _ in ()).throw(
                RuntimeError("quota reached")
            ),
        ),
        SourceAdapter(
            name="openfootball",
            fetch=lambda: [
                {"id": "openfootball:2", "home_team": "B"}
            ],
        ),
    ]

    result = collect_from_adapters(
        adapters,
        window_start=date(2026, 10, 31),
        window_end=date(2026, 11, 29),
    )

    assert result["status"] == "partial"
    assert result["records_collected"] == 2
    assert result["sources"]["api_football"]["status"] == "error"
    assert result["sources"]["espn"]["status"] == "success"
    assert result["sources"]["openfootball"]["status"] == "success"
    assert result["persisted"] is False


def test_partial_provider_result_keeps_available_records():
    adapter = SourceAdapter(
        name="espn",
        fetch=lambda: {
            "source": "ESPN",
            "items": [{"id": "espn:1"}],
            "failures": ["League X unavailable"],
        },
    )

    result = collect_from_adapters(
        [adapter],
        window_start=date(2026, 10, 31),
        window_end=date(2026, 11, 1),
    )

    assert result["status"] == "partial"
    assert result["records_collected"] == 1
    assert result["sources"]["espn"]["failures"] == [
        "League X unavailable"
    ]


def test_invalid_provider_items_are_ignored_and_reported():
    adapter = SourceAdapter(
        name="openfootball",
        fetch=lambda: {
            "items": [{"id": "valid"}, "invalid", None],
            "failures": [],
        },
    )

    result = collect_from_adapters(
        [adapter],
        window_start=date(2026, 10, 31),
        window_end=date(2026, 10, 31),
    )

    source = result["sources"]["openfootball"]
    assert source["records_found"] == 1
    assert source["status"] == "partial"
    assert len(source["failures"]) == 1


def test_unconfigured_or_unselected_source_is_reported_as_skipped():
    adapter = SourceAdapter(
        name="openligadb",
        fetch=None,
        skip_reason="No competitions selected.",
    )

    result = collect_from_adapters(
        [adapter],
        window_start=date(2026, 10, 31),
        window_end=date(2026, 11, 1),
    )

    assert result["sources"]["openligadb"]["status"] == "skipped"
    assert result["sources_skipped"] == 1
    assert result["records_collected"] == 0


def test_selected_sources_are_validated_without_network_calls():
    adapters = build_default_adapters(
        days_ahead=7,
        today=date(2026, 10, 31),
        selected_sources={"espn", "openfootball"},
    )

    assert {adapter.name for adapter in adapters} == {
        "espn", "openfootball"
    }


def test_openligadb_requires_explicit_shortcuts_and_caps_them():
    adapters = build_default_adapters(
        days_ahead=7,
        today=date(2026, 10, 31),
        selected_sources={"openligadb"},
    )

    assert len(adapters) == 1
    assert adapters[0].skip_reason

    try:
        build_default_adapters(
            days_ahead=7,
            today=date(2026, 10, 31),
            selected_sources={"openligadb"},
            openligadb_shortcuts=[f"lg{i}" for i in range(13)],
        )
    except ValueError as exc:
        assert "12 compétitions maximum" in str(exc)
    else:
        raise AssertionError("La limite OpenLigaDB n'a pas été appliquée.")


def test_empty_source_selection_does_not_activate_providers():
    adapters = build_default_adapters(
        days_ahead=7,
        today=date(2026, 10, 31),
        selected_sources=set(),
    )
    assert adapters == []


def test_duplicate_adapters_are_rejected():
    adapter = SourceAdapter(name="espn", fetch=lambda: [])
    try:
        collect_from_adapters(
            [adapter, adapter],
            window_start=date(2026, 10, 31),
            window_end=date(2026, 11, 1),
        )
    except ValueError as exc:
        assert "une fois" in str(exc)
    else:
        raise AssertionError("Les fournisseurs dupliqués n'ont pas été refusés.")


def test_invalid_collection_window_is_rejected():
    try:
        collect_from_adapters(
            [],
            window_start=date(2026, 11, 1),
            window_end=date(2026, 10, 31),
        )
    except ValueError as exc:
        assert "window_end" in str(exc)
    else:
        raise AssertionError("Une fenêtre inversée a été acceptée.")


def test_openligadb_throttles_after_failed_attempt(monkeypatch):
    import time
    from backend.app import providers

    calls = []
    sleeps = []

    def fake_catalog(season):
        return [
            {"league_shortcut": "bl1", "league_name": "Bundesliga", "season": 2025},
            {"league_shortcut": "bl1", "league_name": "Bundesliga", "season": 2026},
        ]

    def fake_matches(shortcut, season):
        calls.append(season)
        if len(calls) == 1:
            raise RuntimeError("temporary failure")
        return []

    monkeypatch.setattr(
        providers, "fetch_openligadb_available_leagues", fake_catalog
    )
    monkeypatch.setattr(
        providers, "fetch_openligadb_season_matches", fake_matches
    )
    monkeypatch.setattr(time, "sleep", lambda delay: sleeps.append(delay))

    adapters = build_default_adapters(
        days_ahead=7,
        today=date(2026, 10, 31),
        selected_sources={"openligadb"},
        openligadb_shortcuts=["bl1"],
    )

    payload = adapters[0].fetch()

    assert calls == [2025, 2026]
    assert sleeps == [1.05]
    assert payload["competitions_attempted"] == 2
    assert payload["competitions_processed"] == 1
    assert len(payload["failures"]) == 1

