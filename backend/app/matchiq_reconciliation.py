"""Read-only reconciliation planner for MatchIQ provider observations.

No database access and no persistence are performed here.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Iterable

from backend.app.match_identity import (
    extract_source_identifier,
    match_identity,
    merge_match_observations,
    normalize_source,
    same_fixture,
    source_priority,
)

BASE_FIELDS = (
    "competition",
    "home_team",
    "away_team",
    "kickoff",
    "home_score",
    "away_score",
)

RESERVED_FIELDS = {
    "id", "data_source", "updated_at",
    "external_id", "source_scope",
}

MISSING = (None, "", [], {})


def _stamp(value: str | None) -> str:
    if value:
        return value
    return datetime.now(timezone.utc).isoformat()


def _valid_fixture(row: dict) -> bool:
    return bool(
        match_identity(row)
        and row.get("kickoff")
        and same_fixture(row, row)
    )



def _build_existing_observations(
    rows: Iterable[dict],
) -> dict[str, list[dict]]:
    """Rebuild provider rows, retaining the latest value per field."""
    latest = {}

    for observation in rows:
        match_id = str(observation.get("match_id") or "")
        source = normalize_source(observation.get("source"))
        external_id = str(observation.get("external_id") or "")
        field = str(observation.get("field_name") or "")

        if not match_id or not source or not external_id or not field:
            raise ValueError("Observation existante sans identité complète.")

        try:
            value = json.loads(observation["value_json"])
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"Observation JSON invalide pour {match_id}/{source}."
            ) from exc

        try:
            observation_id = int(observation.get("id") or 0)
        except (TypeError, ValueError):
            observation_id = 0

        rank = (
            str(observation.get("observed_at") or ""),
            observation_id,
        )
        key = (match_id, source, external_id, field)

        if key not in latest or rank > latest[key][0]:
            latest[key] = (
                rank,
                value,
                observation.get("source_label") or source,
                observation.get("record_updated_at"),
            )

    grouped = {}
    for (match_id, source, external_id, field), (
        _rank, value, source_label, record_updated_at
    ) in sorted(latest.items()):
        key = (match_id, source, external_id)
        row = grouped.setdefault(key, {
            "id": external_id,
            "data_source": source_label,
            "updated_at": record_updated_at,
        })
        row[field] = value
        if record_updated_at and (
            not row.get("updated_at")
            or str(record_updated_at) > str(row["updated_at"])
        ):
            row["updated_at"] = record_updated_at

    result = defaultdict(list)
    for (match_id, _source, _external_id), row in grouped.items():
        result[match_id].append(row)

    return dict(result)


def _source_link_key(link: dict) -> tuple[str, str, str]:
    return (
        str(link.get("entity_type") or ""),
        normalize_source(link.get("source")),
        str(link.get("external_id") or ""),
    )


def _observation_rows_for_master(
    master_id: str,
    master: dict,
    observations_by_master: dict[str, list[dict]],
) -> list[dict]:
    rows = observations_by_master.get(master_id)

    if rows:
        # One current row per provider is expected in the migrated baseline.
        by_source = {}
        for row in rows:
            source = normalize_source(row.get("data_source"))
            if source in by_source:
                raise ValueError(
                    f"Plusieurs observations de base pour {master_id}/{source}."
                )
            by_source[source] = row
        return list(by_source.values())

    # Single-source matches have no baseline observations.
    return [dict(master)]


def _observation_proposals(
    rows: list[dict],
    *,
    entity_type: str,
    master_id: str,
    observed_at: str,
    existing_values: dict[tuple[str, str, str], Any] | None = None,
) -> list[dict]:
    proposals = []

    for row in rows:
        parsed = extract_source_identifier(row)
        if parsed is None:
            raise ValueError(
                f"Identifiant fournisseur non reconnu : {row.get('id')!r}."
            )

        fields = set(BASE_FIELDS)
        fields.update(
            key for key in row
            if key not in RESERVED_FIELDS
        )

        for field in sorted(fields):
            if field not in row:
                continue

            observation_key = (
                parsed["source"],
                parsed["external_id"],
                field,
            )
            if (
                existing_values is not None
                and observation_key in existing_values
                and existing_values[observation_key] == row[field]
            ):
                continue

            proposals.append({
                "entity_type": entity_type,
                "match_id": master_id,
                "source": parsed["source"],
                "source_label": parsed["source_label"],
                "external_id": parsed["external_id"],
                "field_name": field,
                "value_json": json.dumps(
                    row[field],
                    ensure_ascii=False,
                    separators=(",", ":"),
                    default=str,
                ),
                "observed_at": observed_at,
                "record_updated_at": row.get("updated_at"),
                "observation_kind": "refresh",
            })

    return proposals


def _link_proposal(
    row: dict,
    *,
    entity_type: str,
    master_id: str,
    registered_at: str,
) -> dict:
    parsed = extract_source_identifier(row)
    if parsed is None:
        raise ValueError(
            f"Identifiant fournisseur non reconnu : {row.get('id')!r}."
        )

    return {
        "entity_type": entity_type,
        "match_id": master_id,
        "source": parsed["source"],
        "source_label": parsed["source_label"],
        "external_id": parsed["external_id"],
        "source_scope": parsed.get("source_scope"),
        "identifier_kind": parsed["identifier_kind"],
        "registered_at": registered_at,
        "last_seen_at": registered_at,
        "record_updated_at": row.get("updated_at"),
    }


def _effective_rows(
    current_rows: list[dict],
    incoming_rows: list[dict],
) -> list[dict]:
    """Use the latest incoming row for a provider, not its old baseline."""
    by_source = {}

    for row in current_rows:
        source = normalize_source(row.get("data_source"))
        if source in by_source:
            raise ValueError(
                f"Plusieurs lignes courantes pour le fournisseur {source}."
            )
        by_source[source] = dict(row)

    incoming_sources = set()
    for row in incoming_rows:
        source = normalize_source(row.get("data_source"))
        if source in incoming_sources:
            raise ValueError(
                f"Plusieurs nouvelles lignes pour le fournisseur {source}."
            )
        incoming_sources.add(source)
        by_source[source] = dict(row)

    return list(by_source.values())



def _make_group(
    *,
    action: str,
    master_id: str,
    master: dict | None,
    current_rows: list[dict],
    incoming_rows: list[dict],
    entity_type: str,
    observed_at: str,
    new_match: bool,
    known_source_links: set[tuple[str, str]] | None = None,
    existing_open_conflicts: list[dict] | None = None,
) -> dict:
    effective = _effective_rows(current_rows, incoming_rows)

    merged = merge_match_observations(
        effective,
        entity_type=entity_type,
    )
    conflicts = merged.get("source_conflicts") or []
    conflict_fields = {item["field"] for item in conflicts}

    candidate_updates = {}

    # Un score ne peut être proposé que si sa propre source
    # fournit une preuve explicite de fin du match lors de cette collecte.
    # Une ancienne observation ne peut jamais autoriser seule une mise à jour.
    incoming_by_source = {
        normalize_source(row.get("data_source")): row
        for row in incoming_rows
    }
    field_sources = merged.get("field_sources") or {}

    if master is not None:
        for field in ("home_score", "away_score"):
            old_value = master.get(field)
            new_value = merged.get(field)
            score_source = normalize_source(field_sources.get(field))
            evidence = incoming_by_source.get(score_source)

            final_confirmed = False

            if evidence is not None and score_source == "api_football":
                status = str(
                    evidence.get("fixture_status") or ""
                ).strip().upper()
                final_confirmed = status in {"FT", "AET", "PEN"}

            elif evidence is not None and score_source == "espn":
                status = str(
                    evidence.get("espn_status") or ""
                ).strip().lower()
                final_confirmed = (
                    status == "post"
                    and evidence.get("espn_completed") is True
                )

            if (
                old_value is None
                and new_value is not None
                and field not in conflict_fields
                and final_confirmed
            ):
                candidate_updates[field] = new_value

    merged["id"] = master_id

    known = known_source_links or set()

    # Relier chaque fournisseur déjà connu à son identifiant externe,
    # puis reconstruire les dernières valeurs actuellement enregistrées.
    known_external_by_source = {}
    for source, external_id in known:
        normalized_source = normalize_source(source)
        external_id = str(external_id)
        previous = known_external_by_source.get(normalized_source)

        if previous is not None and previous != external_id:
            raise ValueError(
                f"Plusieurs identifiants existants pour {master_id}/{normalized_source}."
            )

        known_external_by_source[normalized_source] = external_id

    existing_values = {}
    for current_row in current_rows:
        source = normalize_source(current_row.get("data_source"))
        external_id = known_external_by_source.get(source)

        if external_id is None:
            continue

        for field, value in current_row.items():
            if field not in RESERVED_FIELDS:
                existing_values[(source, external_id, field)] = value

    source_links_to_register = []
    source_links_to_update = []

    for row in incoming_rows:
        parsed = extract_source_identifier(row)
        if parsed is None:
            raise ValueError(
                f"Identifiant fournisseur non reconnu : {row.get('id')!r}."
            )

        key = (parsed["source"], parsed["external_id"])

        if key in known:
            source_links_to_update.append({
                "entity_type": entity_type,
                "match_id": master_id,
                "source": parsed["source"],
                "source_label": parsed["source_label"],
                "external_id": parsed["external_id"],
                "last_seen_at": observed_at,
                "record_updated_at": row.get("updated_at"),
            })
        else:
            source_links_to_register.append(_link_proposal(
                row,
                entity_type=entity_type,
                master_id=master_id,
                registered_at=observed_at,
            ))

    observations = _observation_proposals(
        incoming_rows,
        entity_type=entity_type,
        master_id=master_id,
        observed_at=observed_at,
        existing_values=existing_values,
    )

    return {
        "action": action,
        "match_id": master_id,
        "new_match": new_match,
        "sources": sorted({
            normalize_source(row.get("data_source"))
            for row in effective
        }),
        "incoming_sources": sorted({
            normalize_source(row.get("data_source"))
            for row in incoming_rows
        }),
        "merged": merged,
        "source_conflicts": conflicts,
        "existing_open_conflicts_to_preserve": [
            dict(item) for item in (existing_open_conflicts or [])
        ],
        "candidate_updates": candidate_updates,
        "source_links_to_register": source_links_to_register,
        "source_links_to_update": source_links_to_update,
        "observations_to_record": observations,
    }




def reconciliation_state_fingerprint(
    existing_matches: Iterable[dict],
    existing_source_links: Iterable[dict],
    existing_observations: Iterable[dict],
    existing_conflicts: Iterable[dict],
    *,
    entity_type: str = "fixture",
) -> str:
    """Fingerprint the exact database state used to build a reconciliation plan.

    Row ordering is ignored. Relevant values and identifiers are preserved.
    Historical source links and conflicts are excluded from a fixture plan.
    """
    def canonical_rows(rows):
        encoded = [
            json.dumps(
                dict(row),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            for row in rows
        ]
        return sorted(encoded)

    matches = [dict(row) for row in existing_matches]

    links = [
        dict(row) for row in existing_source_links
        if isinstance(row, dict)
        and row.get("entity_type") == entity_type
    ]

    observations = [
        dict(row) for row in existing_observations
        if isinstance(row, dict)
        and row.get("entity_type") in (None, entity_type)
    ]

    conflicts = [
        dict(row) for row in existing_conflicts
        if isinstance(row, dict)
        and row.get("entity_type") == entity_type
        and row.get("status") == "open"
    ]

    payload = {
        "entity_type": entity_type,
        "matches": canonical_rows(matches),
        "source_links": canonical_rows(links),
        "observations": canonical_rows(observations),
        "open_conflicts": canonical_rows(conflicts),
    }

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

def reconcile_collected_matches(
    incoming: Iterable[dict],
    existing_matches: Iterable[dict],
    existing_source_links: Iterable[dict],
    *,
    existing_observations: Iterable[dict] = (),
    existing_conflicts: Iterable[dict] = (),
    entity_type: str = "fixture",
    observed_at: str | None = None,
) -> dict:
    """Build a conservative, read-only reconciliation plan.

    Matching order:
      1. Exact provider identifier already registered.
      2. Unique strict match against an existing master fixture.
      3. Conservative complete-link clustering among new observations.

    Ambiguous and invalid rows are isolated. No writes are performed.
    """
    if entity_type != "fixture":
        raise ValueError(
            "La première version ne réconcilie que les matchs à venir."
        )

    stamp = _stamp(observed_at)

    # Matérialiser les entrées une fois : elles peuvent être des générateurs.
    existing_match_rows = [
        dict(row) for row in existing_matches
    ]
    existing_link_rows = [
        dict(row) for row in existing_source_links
    ]
    existing_observation_rows = [
        dict(row) for row in existing_observations
    ]
    existing_conflict_rows = [
        dict(row) for row in existing_conflicts
    ]

    state_fingerprint = reconciliation_state_fingerprint(
        existing_match_rows,
        existing_link_rows,
        existing_observation_rows,
        existing_conflict_rows,
        entity_type=entity_type,
    )

    masters = {}
    for original in existing_match_rows:
        row = dict(original)
        master_id = str(row.get("id") or "")
        if master_id:
            if master_id in masters:
                raise ValueError(f"Match maître dupliqué : {master_id}.")
            masters[master_id] = row

    links_by_key = {}
    links_by_master = defaultdict(list)
    sources_by_master = defaultdict(set)

    for original in existing_link_rows:
        link = dict(original)
        if link.get("entity_type") != entity_type:
            continue

        key = _source_link_key(link)
        master_id = str(link.get("match_id") or "")

        if not key[1] or not key[2] or not master_id:
            raise ValueError("Lien fournisseur existant incomplet.")

        if key in links_by_key:
            raise ValueError(f"Identifiant fournisseur dupliqué : {key}.")

        if master_id not in masters:
            raise ValueError(
                f"Lien fournisseur orphelin vers le match {master_id}."
            )

        links_by_key[key] = link
        links_by_master[master_id].append(link)
        sources_by_master[master_id].add(key[1])

    observations_by_master = _build_existing_observations(
        existing_observation_rows
    )

    # Baseline observations are expected only for multi-source groups.
    for master_id in observations_by_master:
        if master_id not in masters:
            raise ValueError(
                f"Observations orphelines pour le match {master_id}."
            )

    existing_open_conflicts_by_master = defaultdict(list)
    for original in existing_conflict_rows:
        conflict = dict(original)
        if conflict.get("entity_type") != entity_type:
            continue
        if conflict.get("status") != "open":
            continue

        master_id = str(conflict.get("match_id") or "")
        if master_id not in masters:
            raise ValueError(
                f"Conflit ouvert orphelin pour le match {master_id}."
            )
        existing_open_conflicts_by_master[master_id].append(conflict)

    master_ids = set(links_by_master)
    seen_incoming_ids = {}
    existing_groups = defaultdict(list)
    incoming_sources_by_master = defaultdict(set)
    pending_new = []
    ambiguous = []
    invalid = []
    duplicates = []

    for position, original in enumerate(incoming):
        if not isinstance(original, dict):
            invalid.append({
                "position": position,
                "reason": "invalid_row_type",
            })
            continue

        row = dict(original)
        parsed = extract_source_identifier(row)

        if parsed is None:
            invalid.append({
                "position": position,
                "reason": "unsupported_or_missing_provider_identifier",
                "row": row,
            })
            continue

        if not _valid_fixture(row):
            invalid.append({
                "position": position,
                "reason": "invalid_match_identity_or_kickoff",
                "row": row,
            })
            continue

        source = parsed["source"]
        external_id = parsed["external_id"]
        input_key = (source, external_id)

        if input_key in seen_incoming_ids:
            previous = seen_incoming_ids[input_key]
            if previous == row:
                duplicates.append({
                    "position": position,
                    "reason": "duplicate_input_identifier",
                    "source": source,
                    "external_id": external_id,
                })
            else:
                ambiguous.append({
                    "position": position,
                    "reason": "same_provider_identifier_has_different_payloads",
                    "source": source,
                    "external_id": external_id,
                    "row": row,
                })
            continue

        seen_incoming_ids[input_key] = row
        known = links_by_key.get((entity_type, source, external_id))

        if known is not None:
            master_id = str(known["match_id"])
            master = masters[master_id]

            if match_identity(row) != match_identity(master):
                ambiguous.append({
                    "position": position,
                    "reason": "registered_identifier_identity_mismatch",
                    "match_id": master_id,
                    "row": row,
                })
                continue

            if source in incoming_sources_by_master[master_id]:
                ambiguous.append({
                    "position": position,
                    "reason": "multiple_incoming_rows_from_same_source_for_master",
                    "match_id": master_id,
                    "row": row,
                })
                continue

            incoming_sources_by_master[master_id].add(source)
            existing_groups[master_id].append(row)
            continue

        candidates = [
            master_id
            for master_id in sorted(master_ids)
            if same_fixture(row, masters[master_id])
        ]

        if len(candidates) > 1:
            ambiguous.append({
                "position": position,
                "reason": "multiple_existing_master_candidates",
                "candidate_match_ids": candidates,
                "row": row,
            })
            continue

        if len(candidates) == 1:
            master_id = candidates[0]

            if source in sources_by_master[master_id]:
                ambiguous.append({
                    "position": position,
                    "reason": "source_already_registered_with_different_identifier",
                    "match_id": master_id,
                    "row": row,
                })
                continue

            if source in incoming_sources_by_master[master_id]:
                ambiguous.append({
                    "position": position,
                    "reason": "multiple_incoming_rows_from_same_source_for_master",
                    "match_id": master_id,
                    "row": row,
                })
                continue

            incoming_sources_by_master[master_id].add(source)
            existing_groups[master_id].append(row)
            continue

        pending_new.append({
            "position": position,
            "row": row,
            "source": source,
        })

    # Conservative complete-link clustering among unmatched observations.
    pending_new.sort(key=lambda item: (
        -source_priority(item["source"], domain="fixture"),
        str(item["row"].get("id") or ""),
        item["position"],
    ))

    new_clusters = []

    for item in pending_new:
        row = item["row"]
        source = item["source"]

        compatible = [
            cluster for cluster in new_clusters
            if all(
                same_fixture(row, other["row"])
                for other in cluster
            )
        ]

        eligible = [
            cluster for cluster in compatible
            if all(other["source"] != source for other in cluster)
        ]

        if len(compatible) > 1:
            ambiguous.append({
                "position": item["position"],
                "reason": "multiple_new_cluster_candidates",
                "row": row,
            })
        elif len(compatible) == 1 and len(eligible) == 1:
            eligible[0].append(item)
        elif len(compatible) == 1:
            ambiguous.append({
                "position": item["position"],
                "reason": "same_source_already_in_new_cluster",
                "row": row,
            })
        else:
            new_clusters.append([item])

    groups = []

    for master_id in sorted(existing_groups):
        master = masters[master_id]
        current_rows = _observation_rows_for_master(
            master_id,
            master,
            observations_by_master,
        )

        groups.append(_make_group(
            action="enrich_existing",
            master_id=master_id,
            master=master,
            current_rows=current_rows,
            incoming_rows=existing_groups[master_id],
            entity_type=entity_type,
            observed_at=stamp,
            new_match=False,
            known_source_links={
                (normalize_source(link["source"]), str(link["external_id"]))
                for link in links_by_master[master_id]
            },
            existing_open_conflicts=existing_open_conflicts_by_master[master_id],
        ))

    for cluster in new_clusters:
        rows = [item["row"] for item in cluster]
        primary = sorted(
            rows,
            key=lambda row: (
                -source_priority(
                    row.get("data_source"), domain="fixture"
                ),
                str(row.get("id") or ""),
            ),
        )[0]

        master_id = str(primary["id"])

        if master_id in masters:
            ambiguous.append({
                "position": min(item["position"] for item in cluster),
                "reason": "new_master_id_collides_with_existing_match",
                "match_id": master_id,
                "row": primary,
            })
            continue

        groups.append(_make_group(
            action="insert_new",
            master_id=master_id,
            master=None,
            current_rows=[],
            incoming_rows=rows,
            entity_type=entity_type,
            observed_at=stamp,
            new_match=True,
        ))

    source_conflicts = sum(
        len(group["source_conflicts"]) for group in groups
    )
    candidate_updates = sum(
        len(group["candidate_updates"]) for group in groups
    )
    source_links = sum(
        len(group["source_links_to_register"]) for group in groups
    )
    source_link_updates = sum(
        len(group["source_links_to_update"]) for group in groups
    )
    preserved_conflicts = sum(
        len(group["existing_open_conflicts_to_preserve"])
        for group in groups
    )
    observations = sum(
        len(group["observations_to_record"]) for group in groups
    )

    counts = {
        "incoming_rows": len(seen_incoming_ids),
        "new_groups": sum(g["action"] == "insert_new" for g in groups),
        "existing_groups": sum(
            g["action"] == "enrich_existing" for g in groups
        ),
        "ambiguous_rows": len(ambiguous),
        "invalid_rows": len(invalid),
        "duplicate_rows": len(duplicates),
        "source_conflicts": source_conflicts,
        "candidate_score_updates": candidate_updates,
        "source_links_to_register": source_links,
        "source_links_to_update": source_link_updates,
        "observations_to_record": observations,
        "existing_open_conflicts_preserved": preserved_conflicts,
    }

    return {
        "entity_type": entity_type,
        "state_fingerprint": state_fingerprint,
        "status": (
            "review_required"
            if ambiguous or invalid or source_conflicts or preserved_conflicts
            else "ready_for_review"
        ),
        "persisted": False,
        "summary": counts,
        "groups": groups,
        "ambiguous": ambiguous,
        "invalid": invalid,
        "duplicates": duplicates,
        "note": (
            "Plan en mémoire uniquement. Aucun match, score, lien fournisseur "
            "ou conflit n'a été modifié dans SQLite."
        ),
    }
