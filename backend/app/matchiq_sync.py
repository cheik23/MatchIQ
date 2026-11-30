"""Manual MatchIQ orchestration -> reconciliation -> persistence bridge.

Importing this module performs no network requests and no database writes.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from backend.app.matchiq_reconciliation import reconcile_collected_matches
from backend.app.matchiq_persistence import apply_reconciliation_plan


class SyncPreparationError(RuntimeError):
    """Invalid or incomplete provider collection."""


class PartialCollectionApprovalRequired(RuntimeError):
    """Explicit approval is required before applying partial data."""


class CollectionNotPersistableError(RuntimeError):
    """The provider collection cannot safely be persisted."""


def _load_fixture_state(db_path: str | Path) -> dict:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Base SQLite introuvable : {path}")

    conn = sqlite3.connect(
        f"file:{path.as_posix()}?mode=ro",
        uri=True,
        timeout=30,
    )
    conn.row_factory = sqlite3.Row

    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise SyncPreparationError(
                f"Base SQLite non intègre : {integrity}."
            )

        required = {
            "matches",
            "matchiq_match_sources",
            "matchiq_match_observations",
            "matchiq_match_conflicts",
        }
        present = {
            row[0]
            for row in conn.execute("""
                SELECT name FROM sqlite_master
                WHERE type = 'table'
            """)
        }
        missing = required - present
        if missing:
            raise SyncPreparationError(
                "Tables manquantes : " + ", ".join(sorted(missing))
            )

        return {
            "matches": [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM matches ORDER BY id"
                )
            ],
            "links": [
                dict(row)
                for row in conn.execute("""
                    SELECT * FROM matchiq_match_sources
                    WHERE entity_type = 'fixture'
                    ORDER BY match_id, source, external_id
                """)
            ],
            "observations": [
                dict(row)
                for row in conn.execute("""
                    SELECT * FROM matchiq_match_observations
                    WHERE entity_type = 'fixture'
                    ORDER BY id
                """)
            ],
            "conflicts": [
                dict(row)
                for row in conn.execute("""
                    SELECT * FROM matchiq_match_conflicts
                    WHERE entity_type = 'fixture' AND status = 'open'
                    ORDER BY id
                """)
            ],
        }
    finally:
        conn.close()


def _collection_metadata(collection: dict) -> dict:
    if not isinstance(collection, dict):
        raise SyncPreparationError(
            "Le résultat de collecte doit être un dictionnaire."
        )

    status = collection.get("status")
    if status not in {"ok", "partial", "error", "no_data"}:
        raise SyncPreparationError(
            f"Statut global de collecte inconnu : {status!r}."
        )

    items = collection.get("items")
    sources = collection.get("sources")

    if not isinstance(items, list):
        raise SyncPreparationError(
            "Le résultat de collecte ne contient pas une liste items."
        )
    if not isinstance(sources, dict):
        raise SyncPreparationError(
            "Le résultat de collecte ne contient pas un état des sources."
        )

    if any(not isinstance(item, dict) for item in items):
        raise SyncPreparationError(
            "La collecte contient un élément qui n'est pas un match."
        )

    source_summary = {}
    for name, result in sources.items():
        if not isinstance(result, dict):
            raise SyncPreparationError(
                f"État fournisseur invalide : {name}."
            )

        source_status = result.get("status")
        if source_status not in {
            "success", "partial", "error", "no_data", "skipped"
        }:
            raise SyncPreparationError(
                f"Statut fournisseur inconnu : {name}/{source_status}."
            )

        failures = result.get("failures") or []
        source_summary[name] = {
            "status": source_status,
            "records_found": result.get("records_found", 0),
            "failures": [str(value) for value in failures],
            "note": result.get("note"),
            "metrics": result.get("metrics") or {},
        }

    if status == "ok" and not items:
        raise SyncPreparationError(
            "Une collecte vide ne peut pas être déclarée ok."
        )
    if status == "partial" and not items:
        raise SyncPreparationError(
            "Une collecte partielle sans match ne peut pas être persistée."
        )
    if status == "error" and items:
        raise SyncPreparationError(
            "Incohérence : collecte en erreur avec des matchs retournés."
        )

    return {
        "status": status,
        "window_start": collection.get("window_start"),
        "window_end": collection.get("window_end"),
        "records_collected": len(items),
        "sources_requested": collection.get("sources_requested", len(sources)),
        "sources_with_data": collection.get("sources_with_data", 0),
        "sources_failed": collection.get("sources_failed", 0),
        "sources_skipped": collection.get("sources_skipped", 0),
        "sources": source_summary,
        "persistable": status in {"ok", "partial"} and bool(items),
    }


def build_sync_plan_from_collection(
    db_path: str | Path,
    collection: dict,
    *,
    observed_at: str | None = None,
) -> dict:
    """Build a no-network, no-write plan from a supplied collection result."""
    metadata = _collection_metadata(collection)

    if collection.get("persisted") is True:
        raise SyncPreparationError(
            "La collecte indique déjà une persistance."
        )

    state = _load_fixture_state(db_path)

    plan = reconcile_collected_matches(
        incoming=collection["items"],
        existing_matches=state["matches"],
        existing_source_links=state["links"],
        existing_observations=state["observations"],
        existing_conflicts=state["conflicts"],
        entity_type="fixture",
        observed_at=observed_at,
    )

    plan["sync_metadata"] = metadata
    plan["persisted"] = False
    plan["sync_note"] = (
        "Aperçu uniquement. La collecte et la réconciliation "
        "n'ont effectué aucune écriture SQLite."
    )
    return plan


def prepare_upcoming_sync_preview(
    db_path: str | Path,
    *,
    days_ahead: int = 30,
    selected_sources: set[str] | None = None,
    openligadb_shortcuts: list[str] | None = None,
) -> dict:
    """Manually collect providers and prepare a preview.

    WARNING: calling this function makes real provider requests.
    Existing provider quotas and cache policies remain in control.
    This function never persists data.
    """
    # Vérifier la base avant tout appel réseau.
    # Une migration absente ne doit pas consommer de quota fournisseur.
    _load_fixture_state(db_path)

    from backend.app.matchiq_orchestrator import collect_upcoming

    collection = collect_upcoming(
        days_ahead=days_ahead,
        selected_sources=selected_sources,
        openligadb_shortcuts=openligadb_shortcuts,
    )

    return build_sync_plan_from_collection(db_path, collection)


def apply_sync_plan(
    db_path: str | Path,
    plan: dict,
    *,
    dry_run: bool = True,
    allow_partial: bool = False,
    backup_dir: str | Path | None = None,
) -> dict:
    """Validate or apply a collection-backed sync plan.

    dry_run=True is the default.
    Partial provider collections require allow_partial=True for writes.
    """
    if not isinstance(plan, dict):
        raise SyncPreparationError("Le plan doit être un dictionnaire.")

    metadata = plan.get("sync_metadata")
    if not isinstance(metadata, dict):
        raise SyncPreparationError(
            "Métadonnées de collecte absentes : plan non issu du service de synchronisation."
        )

    status = metadata.get("status")

    if status in {"error", "no_data"} or not metadata.get("persistable"):
        raise CollectionNotPersistableError(
            f"La collecte de statut {status!r} ne peut pas être persistée."
        )

    if status == "partial" and not dry_run and not allow_partial:
        raise PartialCollectionApprovalRequired(
            "Collecte partielle : fournir allow_partial=True "
            "pour autoriser explicitement cette persistance."
        )

    result = apply_reconciliation_plan(
        db_path,
        plan,
        dry_run=dry_run,
        backup_dir=backup_dir,
    )

    result["collection"] = metadata
    result["note"] = (
        "Collecte partielle explicitement autorisée."
        if status == "partial" and not dry_run
        else result.get("note", "")
    )
    return result
