import json

import pytest

from backend.app.matchiq_reconciliation import (
    reconciliation_state_fingerprint,
    reconcile_collected_matches,
)


def row(source, identifier, **overrides):
    value = {
        "id": identifier,
        "competition": "France · Ligue 1",
        "home_team": "Paris SG",
        "away_team": "Marseille",
        "kickoff": "2026-10-31T19:00:00+00:00",
        "home_score": None,
        "away_score": None,
        "data_source": source,
        "updated_at": "2026-10-31T18:00:00+00:00",
    }
    value.update(overrides)
    return value


def link(source, external_id, master_id):
    return {
        "entity_type": "fixture",
        "match_id": master_id,
        "source": source,
        "source_label": source,
        "external_id": external_id,
        "source_scope": None,
        "identifier_kind": "provider_id",
    }


def test_new_cross_source_fixture_group_uses_priority_master():
    api = row("api_football", "api-football:100")
    espn = row("espn", "espn-fra.1-500", venue="Stade")

    result = reconcile_collected_matches(
        [espn, api],
        [],
        [],
        observed_at="2026-10-31T20:00:00+00:00",
    )

    assert result["status"] == "ready_for_review"
    assert result["persisted"] is False
    assert result["summary"]["new_groups"] == 1
    assert result["summary"]["source_links_to_register"] == 2

    group = result["groups"][0]
    assert group["action"] == "insert_new"
    assert group["match_id"] == "api-football:100"
    assert set(group["sources"]) == {"api_football", "espn"}
    assert group["merged"]["venue"] == "Stade"


def test_new_fixture_is_matched_to_existing_master_by_unique_identity():
    master_id = "api-football:100"
    master = row("api_football", master_id)

    incoming = row(
        "espn",
        "espn-fra.1-500",
        home_score=2,
        away_score=1,
        espn_status="post",
        espn_completed=True,
    )

    result = reconcile_collected_matches(
        [incoming],
        [master],
        [link("api_football", "100", master_id)],
    )

    assert result["summary"]["existing_groups"] == 1
    assert result["summary"]["new_groups"] == 0
    group = result["groups"][0]
    assert group["match_id"] == master_id
    assert group["candidate_updates"] == {
        "home_score": 2,
        "away_score": 1,
    }
    assert group["action"] == "enrich_existing"


def test_exact_provider_identifier_takes_priority_over_fuzzy_matching():
    master_id = "api-football:100"
    master = row("api_football", master_id)

    incoming = row("API-FOOTBALL", "api-football:100", home_score=1)

    result = reconcile_collected_matches(
        [incoming],
        [master],
        [link("api_football", "100", master_id)],
    )

    assert result["summary"]["existing_groups"] == 1
    assert result["ambiguous"] == []
    assert result["groups"][0]["match_id"] == master_id
    assert result["groups"][0]["source_links_to_register"] == []
    assert len(result["groups"][0]["source_links_to_update"]) == 1


def test_multiple_existing_candidates_are_not_merged():
    first = row("api_football", "api-football:100")
    second = row("api_football", "api-football:101")

    incoming = row("espn", "espn-fra.1-500")

    result = reconcile_collected_matches(
        [incoming],
        [first, second],
        [
            link("api_football", "100", first["id"]),
            link("api_football", "101", second["id"]),
        ],
    )

    assert result["summary"]["ambiguous_rows"] == 1
    assert result["summary"]["new_groups"] == 0
    assert result["groups"] == []
    assert result["ambiguous"][0]["reason"] == (
        "multiple_existing_master_candidates"
    )


def test_source_already_registered_with_new_id_is_ambiguous():
    master_id = "api-football:100"
    master = row("api_football", master_id)

    incoming = row("api_football", "api-football:999")

    result = reconcile_collected_matches(
        [incoming],
        [master],
        [link("api_football", "100", master_id)],
    )

    assert result["summary"]["ambiguous_rows"] == 1
    assert result["ambiguous"][0]["reason"] == (
        "source_already_registered_with_different_identifier"
    )


def test_exact_id_with_different_teams_is_not_attached():
    master_id = "api-football:100"
    master = row("api_football", master_id)

    incoming = row(
        "api_football",
        "api-football:100",
        home_team="Lyon",
        away_team="Nice",
    )

    result = reconcile_collected_matches(
        [incoming],
        [master],
        [link("api_football", "100", master_id)],
    )

    assert result["summary"]["ambiguous_rows"] == 1
    assert result["ambiguous"][0]["reason"] == (
        "registered_identifier_identity_mismatch"
    )


def test_existing_baseline_conflict_is_preserved_after_same_source_refresh():
    master_id = "api-football:100"
    master = row("api_football", master_id, home_score=2, away_score=0)

    links = [
        link("api_football", "100", master_id),
        link("espn", "fra.1:500", master_id),
    ]

    baseline = []
    for source, external_id, home_score, away_score in (
        ("api_football", "100", 2, 0),
        ("espn", "fra.1:500", 1, 0),
    ):
        for field, value in (
            ("competition", "France · Ligue 1"),
            ("home_team", "Paris SG"),
            ("away_team", "Marseille"),
            ("kickoff", "2026-10-31T19:00:00+00:00"),
            ("home_score", home_score),
            ("away_score", away_score),
        ):
            baseline.append({
                "match_id": master_id,
                "source": source,
                "source_label": source,
                "external_id": external_id,
                "field_name": field,
                "value_json": json.dumps(value),
                "record_updated_at": "2026-10-31T18:00:00+00:00",
            })

    refreshed_espn = row(
        "espn",
        "espn-fra.1-500",
        home_score=3,
        away_score=0,
    )

    result = reconcile_collected_matches(
        [refreshed_espn],
        [master],
        links,
        existing_observations=baseline,
    )

    group = result["groups"][0]
    conflicts = {
        conflict["field"]
        for conflict in group["source_conflicts"]
    }

    assert "home_score" in conflicts
    assert group["merged"]["home_score"] == 2
    assert group["candidate_updates"] == {}


def test_invalid_provider_identifier_is_rejected():
    incoming = row("espn", "unknown-event-500")

    result = reconcile_collected_matches([incoming], [], [])

    assert result["summary"]["invalid_rows"] == 1
    assert result["groups"] == []


def test_duplicate_input_provider_identifier_is_counted_once():
    incoming = row("espn", "espn-fra.1-500")

    result = reconcile_collected_matches(
        [incoming, dict(incoming)],
        [],
        [],
    )

    assert result["summary"]["duplicate_rows"] == 1
    assert result["summary"]["new_groups"] == 1
    assert result["summary"]["source_links_to_register"] == 1


def test_history_is_not_silently_processed_as_fixtures():
    with pytest.raises(ValueError, match="ne réconcilie que"):
        reconcile_collected_matches(
            [],
            [],
            [],
            entity_type="history",
        )


def test_existing_open_conflict_survives_when_new_values_concord():
    master_id = "api-football:100"
    master = row("api_football", master_id, home_score=2, away_score=0)

    links = [
        link("api_football", "100", master_id),
        link("espn", "fra.1:500", master_id),
    ]

    baseline = []
    for source, external_id, home_score, away_score in (
        ("api_football", "100", 2, 0),
        ("espn", "fra.1:500", 1, 0),
    ):
        for field, value in (
            ("competition", "France · Ligue 1"),
            ("home_team", "Paris SG"),
            ("away_team", "Marseille"),
            ("kickoff", "2026-10-31T19:00:00+00:00"),
            ("home_score", home_score),
            ("away_score", away_score),
        ):
            baseline.append({
                "match_id": master_id,
                "source": source,
                "source_label": source,
                "external_id": external_id,
                "field_name": field,
                "value_json": json.dumps(value),
                "observed_at": "2026-10-31T18:00:00+00:00",
                "record_updated_at": "2026-10-31T18:00:00+00:00",
            })

    old_conflict = {
        "entity_type": "fixture",
        "match_id": master_id,
        "field_name": "home_score",
        "status": "open",
        "details_json": '{"old":"conflict"}',
    }

    refreshed = row(
        "espn", "espn-fra.1-500", home_score=2, away_score=0
    )

    result = reconcile_collected_matches(
        [refreshed],
        [master],
        links,
        existing_observations=baseline,
        existing_conflicts=[old_conflict],
    )

    group = result["groups"][0]
    assert group["source_conflicts"] == []
    assert group["existing_open_conflicts_to_preserve"] == [old_conflict]
    assert result["summary"]["existing_open_conflicts_preserved"] == 1
    assert result["status"] == "review_required"


def test_existing_source_link_is_updated_not_registered():
    master_id = "api-football:100"
    master = row("api_football", master_id)
    known = link("api_football", "100", master_id)

    refreshed = row("api_football", "api-football:100")

    result = reconcile_collected_matches(
        [refreshed],
        [master],
        [known],
    )

    group = result["groups"][0]
    assert group["source_links_to_register"] == []
    assert len(group["source_links_to_update"]) == 1
    assert group["source_links_to_update"][0]["last_seen_at"]


def test_new_master_id_collision_is_never_proposed():
    master_id = "api-football:100"
    master = row("api_football", master_id)

    result = reconcile_collected_matches(
        [row("api_football", master_id)],
        [master],
        [],
    )

    assert result["groups"] == []
    assert result["summary"]["ambiguous_rows"] == 1
    assert result["ambiguous"][0]["reason"] == (
        "new_master_id_collides_with_existing_match"
    )


def test_latest_existing_observation_per_field_is_selected():
    master_id = "api-football:100"
    master = row("api_football", master_id)
    links = [
        link("api_football", "100", master_id),
        link("espn", "fra.1:500", master_id),
    ]

    observations = []
    for source, external_id in (
        ("api_football", "100"),
        ("espn", "fra.1:500"),
    ):
        base = {
            "match_id": master_id,
            "source": source,
            "source_label": source,
            "external_id": external_id,
            "record_updated_at": "2026-10-31T18:00:00+00:00",
        }
        for field, value in (
            ("competition", "France · Ligue 1"),
            ("home_team", "Paris SG"),
            ("away_team", "Marseille"),
            ("kickoff", "2026-10-31T19:00:00+00:00"),
        ):
            observations.append({
                **base,
                "field_name": field,
                "value_json": json.dumps(value),
                "observed_at": "2026-10-31T18:00:00+00:00",
                "id": 1,
            })

    for observation_id, observed_at, value in (
        (10, "2026-10-31T18:00:00+00:00", "Ancien stade"),
        (11, "2026-10-31T19:00:00+00:00", "Nouveau stade"),
    ):
        observations.append({
            "match_id": master_id,
            "source": "espn",
            "source_label": "espn",
            "external_id": "fra.1:500",
            "field_name": "venue",
            "value_json": json.dumps(value),
            "observed_at": observed_at,
            "record_updated_at": observed_at,
            "id": observation_id,
        })

    result = reconcile_collected_matches(
        [row("football-data.org", "football-data-org:500")],
        [master],
        links,
        existing_observations=observations,
    )

    assert result["groups"][0]["merged"]["venue"] == "Nouveau stade"



def test_identical_provider_refresh_does_not_duplicate_observations():
    master_id = "api-football:100"
    master = row(
        "api_football",
        master_id,
        home_score=None,
        away_score=None,
    )

    result = reconcile_collected_matches(
        [dict(master)],
        [master],
        [link("api_football", "100", master_id)],
        observed_at="2026-10-31T21:00:00+00:00",
    )

    group = result["groups"][0]

    assert group["observations_to_record"] == []
    assert result["summary"]["observations_to_record"] == 0
    assert len(group["source_links_to_update"]) == 1
    assert group["source_links_to_update"][0]["last_seen_at"] == (
        "2026-10-31T21:00:00+00:00"
    )


def test_provider_refresh_records_only_changed_fields():
    master_id = "api-football:100"
    master = row(
        "api_football",
        master_id,
        home_score=None,
        away_score=None,
    )
    refreshed = row(
        "api_football",
        master_id,
        home_score=2,
        away_score=None,
    )

    result = reconcile_collected_matches(
        [refreshed],
        [master],
        [link("api_football", "100", master_id)],
    )

    proposals = result["groups"][0]["observations_to_record"]

    assert len(proposals) == 1
    assert proposals[0]["field_name"] == "home_score"
    assert proposals[0]["value_json"] == "2"
    assert result["summary"]["observations_to_record"] == 1


def test_api_football_score_candidate_requires_final_status():
    master_id = "api-football:100"
    master = row("api_football", master_id)

    final_result = row(
        "api_football",
        master_id,
        home_score=2,
        away_score=1,
        fixture_status="FT",
    )

    accepted = reconcile_collected_matches(
        [final_result],
        [master],
        [link("api_football", "100", master_id)],
    )

    assert accepted["groups"][0]["candidate_updates"] == {
        "home_score": 2,
        "away_score": 1,
    }

    non_final_result = dict(final_result)
    non_final_result["fixture_status"] = "NS"

    rejected = reconcile_collected_matches(
        [non_final_result],
        [master],
        [link("api_football", "100", master_id)],
    )

    assert rejected["groups"][0]["candidate_updates"] == {}


def test_espn_live_score_is_not_a_final_score_candidate():
    master_id = "api-football:100"
    master = row("api_football", master_id)

    live_row = row(
        "espn",
        "espn-fra.1-500",
        home_score=2,
        away_score=1,
        espn_status="in",
        espn_completed=False,
    )

    result = reconcile_collected_matches(
        [live_row],
        [master],
        [link("api_football", "100", master_id)],
    )

    assert result["groups"][0]["candidate_updates"] == {}


def test_legacy_score_observation_without_fresh_final_status_is_not_candidate():
    master_id = "api-football:100"
    master = row("api_football", master_id)

    links = [
        link("api_football", "100", master_id),
        link("espn", "fra.1:500", master_id),
    ]

    baseline = []
    for field, value in (
        ("competition", "France · Ligue 1"),
        ("home_team", "Paris SG"),
        ("away_team", "Marseille"),
        ("kickoff", "2026-10-31T19:00:00+00:00"),
        ("home_score", 2),
        ("away_score", 1),
    ):
        baseline.append({
            "match_id": master_id,
            "source": "espn",
            "source_label": "espn",
            "external_id": "fra.1:500",
            "field_name": field,
            "value_json": __import__("json").dumps(value),
            "observed_at": "2026-10-31T18:00:00+00:00",
            "record_updated_at": "2026-10-31T18:00:00+00:00",
            "id": len(baseline) + 1,
        })

    # La collecte actuelle ne fournit que l'API-Football sans statut final
    # ni score. Les anciens scores ESPN ne constituent pas une confirmation.
    refreshed_api = row("api_football", master_id)

    result = reconcile_collected_matches(
        [refreshed_api],
        [master],
        links,
        existing_observations=baseline,
    )

    assert result["groups"][0]["merged"]["home_score"] == 2
    assert result["groups"][0]["merged"]["away_score"] == 1
    assert result["groups"][0]["candidate_updates"] == {}


def test_state_fingerprint_is_order_independent_and_detects_changes():
    master = row("api_football", "api-football:100")
    second = row("espn", "espn-fra.1-500")

    links = [
        link("api_football", "100", master["id"]),
        link("espn", "fra.1:500", master["id"]),
    ]

    observations = [
        {
            "match_id": master["id"],
            "source": "api_football",
            "external_id": "100",
            "field_name": "home_score",
            "value_json": "null",
        }
    ]

    conflicts = [{
        "entity_type": "fixture",
        "match_id": master["id"],
        "field_name": "home_score",
        "status": "open",
        "details_json": '{"observations":[]}',
    }]

    first = reconciliation_state_fingerprint(
        [master], links, observations, conflicts
    )

    reordered = reconciliation_state_fingerprint(
        [master], list(reversed(links)),
        list(reversed(observations)), conflicts
    )

    changed_master = dict(master)
    changed_master["kickoff"] = "2026-11-01T19:00:00+00:00"

    changed = reconciliation_state_fingerprint(
        [changed_master], links, observations, conflicts
    )

    assert first == reordered
    assert first != changed

