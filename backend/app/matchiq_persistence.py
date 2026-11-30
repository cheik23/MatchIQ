"""Transactional persistence for MatchIQ fixture reconciliation plans.

Dry-run is the default. No provider/network calls are performed.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.app.matchiq_reconciliation import (
    reconciliation_state_fingerprint,
)


class PersistenceError(RuntimeError):
    """Base class for persistence errors."""


class StaleReconciliationPlanError(PersistenceError):
    """Raised when the database differs from the state used by the plan."""


class InvalidReconciliationPlanError(PersistenceError):
    """Raised when a plan is incomplete, unsupported or unsafe."""


REQUIRED_TABLES = {
    "matches",
    "matchiq_match_sources",
    "matchiq_match_observations",
    "matchiq_match_conflicts",
}


def _readonly_connection(path: Path) -> sqlite3.Connection:
    resolved = path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Base SQLite introuvable : {resolved}")

    conn = sqlite3.connect(
        f"file:{resolved.as_posix()}?mode=ro",
        uri=True,
        timeout=30,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _required_tables(conn: sqlite3.Connection) -> None:
    present = {
        row[0]
        for row in conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
        """)
    }
    missing = REQUIRED_TABLES - present
    if missing:
        raise PersistenceError(
            "Tables de provenance absentes : " + ", ".join(sorted(missing))
        )


def _database_state(conn: sqlite3.Connection) -> dict:
    _required_tables(conn)

    def rows(sql: str) -> list[dict]:
        return [dict(row) for row in conn.execute(sql)]

    return {
        "matches": rows("SELECT * FROM matches ORDER BY id"),
        "links": rows("""
            SELECT * FROM matchiq_match_sources
            WHERE entity_type = 'fixture'
            ORDER BY match_id, source, external_id
        """),
        "observations": rows("""
            SELECT * FROM matchiq_match_observations
            WHERE entity_type = 'fixture'
            ORDER BY id
        """),
        "conflicts": rows("""
            SELECT * FROM matchiq_match_conflicts
            WHERE entity_type = 'fixture' AND status = 'open'
            ORDER BY id
        """),
    }


def _database_fingerprint(conn: sqlite3.Connection) -> str:
    state = _database_state(conn)
    return reconciliation_state_fingerprint(
        state["matches"],
        state["links"],
        state["observations"],
        state["conflicts"],
        entity_type="fixture",
    )


def _validate_relationships(conn: sqlite3.Connection) -> None:
    orphan_links = conn.execute("""
        SELECT COUNT(*)
        FROM matchiq_match_sources s
        LEFT JOIN matches m ON m.id = s.match_id
        WHERE s.entity_type = 'fixture'
          AND m.id IS NULL
    """).fetchone()[0]

    if orphan_links:
        raise PersistenceError(
            f"{orphan_links} lien(s) fixture sans match maître."
        )

    orphan_observations = conn.execute("""
        SELECT COUNT(*)
        FROM matchiq_match_observations o
        LEFT JOIN matchiq_match_sources s
          ON s.entity_type = o.entity_type
         AND s.match_id = o.match_id
         AND s.source = o.source
         AND s.external_id = o.external_id
        WHERE o.entity_type = 'fixture'
          AND s.match_id IS NULL
    """).fetchone()[0]

    if orphan_observations:
        raise PersistenceError(
            f"{orphan_observations} observation(s) sans lien fournisseur."
        )

    orphan_conflicts = conn.execute("""
        SELECT COUNT(*)
        FROM matchiq_match_conflicts c
        LEFT JOIN matches m ON m.id = c.match_id
        WHERE c.entity_type = 'fixture'
          AND c.status = 'open'
          AND m.id IS NULL
    """).fetchone()[0]

    if orphan_conflicts:
        raise PersistenceError(
            f"{orphan_conflicts} conflit(s) sans match maître."
        )


def _validate_plan(plan: dict) -> dict:
    if not isinstance(plan, dict):
        raise InvalidReconciliationPlanError("Le plan doit être un dictionnaire.")

    if plan.get("entity_type") != "fixture":
        raise InvalidReconciliationPlanError(
            "Cette version ne persiste que les fixtures."
        )

    if plan.get("persisted") is not False:
        raise InvalidReconciliationPlanError(
            "Le plan est déjà marqué comme persisté ou son état est inconnu."
        )

    fingerprint = plan.get("state_fingerprint")
    if (
        not isinstance(fingerprint, str)
        or len(fingerprint) != 64
        or any(c not in "0123456789abcdef" for c in fingerprint)
    ):
        raise InvalidReconciliationPlanError(
            "Empreinte d'état absente ou invalide."
        )

    for key in ("groups", "ambiguous", "invalid", "duplicates"):
        if not isinstance(plan.get(key), list):
            raise InvalidReconciliationPlanError(
                f"Champ du plan invalide : {key}."
            )

    if plan["ambiguous"] or plan["invalid"] or plan["duplicates"]:
        raise InvalidReconciliationPlanError(
            "Le plan contient des lignes ambiguës, invalides ou dupliquées."
        )

    seen_match_ids = set()
    operations = {
        "new_matches": 0,
        "candidate_score_fields": 0,
        "source_links_to_register": 0,
        "source_links_to_update": 0,
        "observations_proposed": 0,
        "conflicts_proposed": 0,
    }

    for group in plan["groups"]:
        if not isinstance(group, dict):
            raise InvalidReconciliationPlanError("Groupe invalide.")

        action = group.get("action")
        if action not in {"insert_new", "enrich_existing"}:
            raise InvalidReconciliationPlanError(
                f"Action non prise en charge : {action!r}."
            )

        match_id = group.get("match_id")
        if not isinstance(match_id, str) or not match_id.strip():
            raise InvalidReconciliationPlanError("Identifiant maître absent.")

        if match_id in seen_match_ids:
            raise InvalidReconciliationPlanError(
                f"Groupe maître dupliqué dans le plan : {match_id}."
            )
        seen_match_ids.add(match_id)

        merged = group.get("merged")
        if not isinstance(merged, dict) or merged.get("id") != match_id:
            raise InvalidReconciliationPlanError(
                f"Données fusionnées invalides pour {match_id}."
            )

        if action == "insert_new":
            required = ("competition", "home_team", "away_team", "kickoff", "data_source")
            if any(not merged.get(field) for field in required):
                raise InvalidReconciliationPlanError(
                    f"Informations obligatoires absentes pour {match_id}."
                )
            operations["new_matches"] += 1

        updates = group.get("candidate_updates")
        if not isinstance(updates, dict):
            raise InvalidReconciliationPlanError(
                f"Propositions de score invalides pour {match_id}."
            )

        for field, value in updates.items():
            if field not in {"home_score", "away_score"}:
                raise InvalidReconciliationPlanError(
                    f"Champ de score non autorisé : {field}."
                )
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise InvalidReconciliationPlanError(
                    f"Valeur de score invalide : {field}={value!r}."
                )
            if field in {
                conflict.get("field")
                for conflict in (group.get("source_conflicts") or [])
            }:
                raise InvalidReconciliationPlanError(
                    f"Un score en conflit est proposé pour {match_id}/{field}."
                )

        operations["candidate_score_fields"] += len(updates)

        for key in ("source_links_to_register", "source_links_to_update"):
            proposals = group.get(key)
            if not isinstance(proposals, list):
                raise InvalidReconciliationPlanError(
                    f"Liste de liens invalide : {key}."
                )

            for link in proposals:
                if (
                    link.get("entity_type") != "fixture"
                    or link.get("match_id") != match_id
                    or not link.get("source")
                    or not link.get("external_id")
                ):
                    raise InvalidReconciliationPlanError(
                        f"Proposition de lien invalide pour {match_id}."
                    )

            operations[
                "source_links_to_register"
                if key == "source_links_to_register"
                else "source_links_to_update"
            ] += len(proposals)

        observations = group.get("observations_to_record")
        if not isinstance(observations, list):
            raise InvalidReconciliationPlanError(
                f"Observations invalides pour {match_id}."
            )

        observed_keys = set()
        for observation in observations:
            if (
                observation.get("entity_type") != "fixture"
                or observation.get("match_id") != match_id
                or not observation.get("source")
                or not observation.get("external_id")
                or not observation.get("field_name")
                or not observation.get("observed_at")
            ):
                raise InvalidReconciliationPlanError(
                    f"Observation incomplète pour {match_id}."
                )

            try:
                json.loads(observation["value_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise InvalidReconciliationPlanError(
                    f"JSON d'observation invalide pour {match_id}."
                ) from exc

            observation_key = (
                observation["source"],
                observation["external_id"],
                observation["field_name"],
            )
            if observation_key in observed_keys:
                raise InvalidReconciliationPlanError(
                    f"Observation répétée dans le plan : {observation_key}."
                )
            observed_keys.add(observation_key)

        operations["observations_proposed"] += len(observations)

        conflicts = group.get("source_conflicts")
        if not isinstance(conflicts, list):
            raise InvalidReconciliationPlanError(
                f"Liste de conflits invalide pour {match_id}."
            )

        for conflict in conflicts:
            if not conflict.get("field") or not isinstance(
                conflict.get("observations"), list
            ):
                raise InvalidReconciliationPlanError(
                    f"Conflit incomplet pour {match_id}."
                )

        operations["conflicts_proposed"] += len(conflicts)

    return operations


def _create_backup(db_path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    backup_path = backup_dir / f"matchiq_pre_reconciliation_{stamp}.sqlite3"

    source = _readonly_connection(db_path)
    destination = sqlite3.connect(str(backup_path), timeout=30)

    try:
        source.backup(destination)
        integrity = destination.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise PersistenceError(
                f"Sauvegarde SQLite invalide : {integrity}."
            )
        destination.commit()
    except Exception:
        destination.close()
        source.close()
        backup_path.unlink(missing_ok=True)
        raise
    else:
        destination.close()
        source.close()

    return backup_path


def _same_json(left: str, right: str) -> bool:
    try:
        return json.loads(left) == json.loads(right)
    except (TypeError, json.JSONDecodeError):
        return left == right


def _insert_match(conn: sqlite3.Connection, group: dict) -> None:
    row = group["merged"]
    updated_at = row.get("updated_at")

    if not updated_at:
        proposals = group["observations_to_record"]
        updated_at = (
            proposals[0]["observed_at"]
            if proposals else datetime.now(timezone.utc).isoformat()
        )

    conn.execute("""
        INSERT INTO matches (
            id, competition, home_team, away_team, kickoff,
            home_score, away_score, data_source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        group["match_id"],
        row["competition"],
        row["home_team"],
        row["away_team"],
        row["kickoff"],
        row.get("home_score"),
        row.get("away_score"),
        row["data_source"],
        updated_at,
    ))


def _apply_candidate_scores(
    conn: sqlite3.Connection,
    group: dict,
) -> int:
    updated = 0

    for field, value in group["candidate_updates"].items():
        cursor = conn.execute(
            f"UPDATE matches SET {field} = ? WHERE id = ? AND {field} IS NULL",
            (value, group["match_id"]),
        )
        if cursor.rowcount != 1:
            raise StaleReconciliationPlanError(
                f"Le score {group['match_id']}/{field} a changé depuis le plan."
            )
        updated += 1

    return updated


def _update_source_links(
    conn: sqlite3.Connection,
    proposals: list[dict],
) -> int:
    updated = 0

    for link in proposals:
        cursor = conn.execute("""
            UPDATE matchiq_match_sources
            SET source_label = ?,
                last_seen_at = ?,
                record_updated_at = ?
            WHERE entity_type = 'fixture'
              AND match_id = ?
              AND source = ?
              AND external_id = ?
        """, (
            link["source_label"],
            link["last_seen_at"],
            link.get("record_updated_at"),
            link["match_id"],
            link["source"],
            link["external_id"],
        ))

        if cursor.rowcount != 1:
            raise StaleReconciliationPlanError(
                "Lien fournisseur introuvable ou modifié : "
                f"{link['source']}/{link['external_id']}."
            )
        updated += 1

    return updated


def _register_source_links(
    conn: sqlite3.Connection,
    proposals: list[dict],
) -> int:
    registered = 0

    for link in proposals:
        collision = conn.execute("""
            SELECT match_id
            FROM matchiq_match_sources
            WHERE entity_type = 'fixture'
              AND source = ?
              AND external_id = ?
        """, (link["source"], link["external_id"])).fetchone()

        if collision is not None:
            raise StaleReconciliationPlanError(
                "Identifiant fournisseur déjà enregistré : "
                f"{link['source']}/{link['external_id']}."
            )

        same_source = conn.execute("""
            SELECT external_id
            FROM matchiq_match_sources
            WHERE entity_type = 'fixture'
              AND match_id = ?
              AND source = ?
        """, (link["match_id"], link["source"])).fetchone()

        if same_source is not None:
            raise StaleReconciliationPlanError(
                f"Source déjà liée au match {link['match_id']}."
            )

        conn.execute("""
            INSERT INTO matchiq_match_sources (
                entity_type, match_id, source, source_label,
                external_id, source_scope, identifier_kind,
                registered_at, last_seen_at, record_updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            link["entity_type"],
            link["match_id"],
            link["source"],
            link["source_label"],
            link["external_id"],
            link.get("source_scope"),
            link["identifier_kind"],
            link["registered_at"],
            link["last_seen_at"],
            link.get("record_updated_at"),
        ))
        registered += 1

    return registered


def _record_observations(
    conn: sqlite3.Connection,
    proposals: list[dict],
) -> tuple[int, int]:
    inserted = 0
    unchanged = 0

    for observation in proposals:
        latest = conn.execute("""
            SELECT value_json
            FROM matchiq_match_observations
            WHERE entity_type = 'fixture'
              AND match_id = ?
              AND source = ?
              AND external_id = ?
              AND field_name = ?
            ORDER BY observed_at DESC, id DESC
            LIMIT 1
        """, (
            observation["match_id"],
            observation["source"],
            observation["external_id"],
            observation["field_name"],
        )).fetchone()

        if latest is not None and _same_json(
            latest["value_json"], observation["value_json"]
        ):
            unchanged += 1
            continue

        conn.execute("""
            INSERT INTO matchiq_match_observations (
                entity_type, match_id, source, source_label,
                external_id, field_name, value_json,
                observed_at, record_updated_at, observation_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'refresh')
        """, (
            observation["entity_type"],
            observation["match_id"],
            observation["source"],
            observation["source_label"],
            observation["external_id"],
            observation["field_name"],
            observation["value_json"],
            observation["observed_at"],
            observation.get("record_updated_at"),
        ))
        inserted += 1

    return inserted, unchanged


def _record_conflicts(
    conn: sqlite3.Connection,
    group: dict,
) -> tuple[int, int]:
    inserted = 0
    already_open = 0

    proposals = group["source_conflicts"]
    observations = group["observations_to_record"]
    detected_at = (
        observations[0]["observed_at"]
        if observations else datetime.now(timezone.utc).isoformat()
    )

    for conflict in proposals:
        details_json = json.dumps(
            conflict,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

        current = conn.execute("""
            SELECT details_json
            FROM matchiq_match_conflicts
            WHERE entity_type = 'fixture'
              AND match_id = ?
              AND field_name = ?
              AND status = 'open'
        """, (group["match_id"], conflict["field"])).fetchall()

        if any(
            _same_json(row["details_json"], details_json)
            for row in current
        ):
            already_open += 1
            continue

        conn.execute("""
            INSERT INTO matchiq_match_conflicts (
                entity_type, match_id, field_name, status,
                details_json, detected_at
            ) VALUES ('fixture', ?, ?, 'open', ?, ?)
        """, (
            group["match_id"],
            conflict["field"],
            details_json,
            detected_at,
        ))
        inserted += 1

    return inserted, already_open


def apply_reconciliation_plan(
    db_path: str | Path,
    plan: dict,
    *,
    dry_run: bool = True,
    backup_dir: str | Path | None = None,
) -> dict:
    """Validate or transactionally apply a fixture reconciliation plan.

    dry_run=True performs read-only validation and is the default.
    dry_run=False creates and verifies a fresh SQLite backup before writing.
    """
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Base SQLite introuvable : {path}")

    operations = _validate_plan(plan)
    expected_fingerprint = plan["state_fingerprint"]

    # First preflight: detect stale plans without creating a backup.
    check = _readonly_connection(path)
    try:
        _required_tables(check)
        current_fingerprint = _database_fingerprint(check)
        _validate_relationships(check)
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()

    if integrity != "ok":
        raise PersistenceError(f"Base SQLite non intègre : {integrity}.")

    if current_fingerprint != expected_fingerprint:
        raise StaleReconciliationPlanError(
            "La base a changé depuis la création du plan. "
            "Il faut reconstruire le plan avant toute persistance."
        )

    if dry_run:
        return {
            "status": "dry_run_validated",
            "persisted": False,
            "operations": operations,
            "backup_path": None,
            "note": "Contrôle en lecture seule ; aucune écriture effectuée.",
        }

    # Fresh online backup; it must represent exactly the planned state.
    destination_dir = (
        Path(backup_dir)
        if backup_dir is not None
        else Path.home() / ".matchiq-backups"
    )
    backup_path = _create_backup(path, destination_dir)

    backup = _readonly_connection(backup_path)
    try:
        backup_integrity = backup.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]
        backup_fingerprint = _database_fingerprint(backup)
    finally:
        backup.close()

    if (
        backup_integrity != "ok"
        or backup_fingerprint != expected_fingerprint
    ):
        raise StaleReconciliationPlanError(
            "La sauvegarde ne correspond pas à l'état prévu par le plan. "
            f"Elle est conservée pour inspection : {backup_path}"
        )

    conn = sqlite3.connect(
        str(path),
        timeout=30,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")

    counts = {
        "matches_inserted": 0,
        "candidate_score_fields_updated": 0,
        "source_links_registered": 0,
        "source_links_updated": 0,
        "observations_inserted": 0,
        "observations_unchanged_skipped": 0,
        "conflicts_inserted": 0,
        "conflicts_already_open": 0,
    }

    try:
        conn.execute("BEGIN IMMEDIATE")
        locked_fingerprint = _database_fingerprint(conn)

        if (
            locked_fingerprint != expected_fingerprint
            or locked_fingerprint != backup_fingerprint
        ):
            raise StaleReconciliationPlanError(
                "La base a changé entre la sauvegarde et le verrouillage. "
                "Transaction annulée."
            )

        for group in plan["groups"]:
            if group["action"] == "insert_new":
                _insert_match(conn, group)
                counts["matches_inserted"] += 1

            counts["candidate_score_fields_updated"] += (
                _apply_candidate_scores(conn, group)
            )

            counts["source_links_updated"] += _update_source_links(
                conn, group["source_links_to_update"]
            )

            counts["source_links_registered"] += _register_source_links(
                conn, group["source_links_to_register"]
            )

            inserted, unchanged = _record_observations(
                conn, group["observations_to_record"]
            )
            counts["observations_inserted"] += inserted
            counts["observations_unchanged_skipped"] += unchanged

            inserted_conflicts, existing_conflicts = _record_conflicts(
                conn, group
            )
            counts["conflicts_inserted"] += inserted_conflicts
            counts["conflicts_already_open"] += existing_conflicts

        _validate_relationships(conn)

        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise PersistenceError(
                f"Échec du contrôle SQLite avant COMMIT : {integrity}."
            )

        conn.commit()

    except Exception:
        if conn.in_transaction:
            conn.rollback()
        conn.close()
        raise
    else:
        conn.close()

    # Post-commit verification. Backup remains available if this fails.
    verification = _readonly_connection(path)
    try:
        integrity_after = verification.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]
        _validate_relationships(verification)
    finally:
        verification.close()

    if integrity_after != "ok":
        raise PersistenceError(
            "Échec du contrôle SQLite après COMMIT. "
            f"Sauvegarde disponible : {backup_path}"
        )

    return {
        "status": "applied",
        "persisted": True,
        "operations": operations,
        "results": counts,
        "backup_path": str(backup_path),
        "integrity_check": integrity_after,
        "note": "Plan appliqué dans une transaction SQLite atomique.",
    }
