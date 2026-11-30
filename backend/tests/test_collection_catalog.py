from __future__ import annotations

from backend.app.collection_catalog import SOURCES, plan_sources


def test_catalogue_maps_requested_fields_and_reports_coverage_gaps():
    plan = plan_sources([
        "fixtures",
        "results",
        "match_events",
        "lineups",
        "player_season_stats",
        "gps_tracking",
    ])

    eligible = {source.source for source in plan.eligible_sources}
    restricted = {source.source for source in plan.restricted_sources}

    assert "openligadb" in eligible
    assert "statsbomb_open_data" in eligible
    assert "whoscored_direct" in restricted
    assert "whoscored_api_sh" in restricted
    assert plan.uncovered_fields == ("player_season_stats", "gps_tracking")


def test_catalogue_include_restricted_only_changes_planning_not_permissions():
    plan = plan_sources(
        ["player_season_stats", "referee_stats", "gps_tracking"],
        include_restricted=True,
    )
    restricted = {source.source for source in plan.restricted_sources}

    assert "whoscored_direct" in restricted
    assert "whoscored_api_sh" in restricted
    assert plan.uncovered_fields == ("gps_tracking",)
    # The catalogue never changes the connector status or activates a provider.
    direct = next(source for source in SOURCES if source.source == "whoscored_direct")
    assert direct.collector_status == "not_enabled"


def test_empty_request_returns_empty_plan():
    plan = plan_sources([])
    assert plan.requested_fields == ()
    assert plan.eligible_sources == ()
    assert plan.restricted_sources == ()
    assert plan.uncovered_fields == ()
