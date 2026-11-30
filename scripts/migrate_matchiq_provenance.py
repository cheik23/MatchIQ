import argparse
import hashlib
import os
import sqlite3
import json
import tempfile
from pathlib import Path
from collections import Counter, defaultdict
from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo

from backend.app.match_identity import (
    extract_source_identifier,
    match_identity,
    same_fixture,
    merge_match_observations,
    source_priority,
    parse_datetime,
    HISTORY_SOURCE_PRIORITY,
)

LIVE_DB = Path("backend/matchiq.sqlite3").resolve()
PARIS = ZoneInfo("Europe/Paris")
STAMP = datetime.now(timezone.utc).isoformat()

def match_day(row):
    raw = str(row.get("kickoff") or "").strip()
    if len(raw) == 10:
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            return None
    parsed = parse_datetime(raw)
    return parsed.astimezone(PARIS).date().isoformat() if parsed else None

def cluster_rows(rows, entity_type):
    hours = 8.0 if entity_type == "fixture" else 36.0
    buckets = defaultdict(list)
    invalid = 0

    for row in rows:
        identity = match_identity(row)
        day = match_day(row)
        if not identity or not day:
            invalid += 1
            continue
        buckets[(*identity, day)].append(row)

    clusters = []
    ambiguous = 0

    for bucket in buckets.values():
        ordered = sorted(
            bucket,
            key=lambda row: (
                parse_datetime(row.get("kickoff"))
                or datetime.max.replace(tzinfo=timezone.utc),
                str(row.get("id") or ""),
            ),
        )
        local_clusters = []

        for row in ordered:
            source = str(row.get("data_source") or "")
            possible = [
                cluster for cluster in local_clusters
                if all(
                    str(other.get("data_source") or "") != source
                    and same_fixture(row, other, max_hours=hours)
                    for other in cluster
                )
            ]

            if len(possible) == 1:
                possible[0].append(row)
            elif len(possible) == 0:
                local_clusters.append([row])
            else:
                # An ambiguous row remains separate; no forced association.
                ambiguous += 1
                local_clusters.append([row])

        clusters.extend(local_clusters)

    return clusters, invalid, ambiguous

def master_row(cluster, domain):
    return sorted(
        cluster,
        key=lambda row: (
            -source_priority(row.get("data_source"), domain=domain),
            str(row.get("id") or ""),
        ),
    )[0]

def classify(cluster):
    scores = set()
    missing = False

    for row in cluster:
        hs, aws = row.get("home_score"), row.get("away_score")
        if hs is None or aws is None:
            missing = True
        else:
            try:
                scores.add((int(hs), int(aws)))
            except (TypeError, ValueError, OverflowError):
                missing = True

    if len(scores) > 1:
        return "conflict"
    if scores and missing:
        return "enrichable"
    if scores:
        return "concordant"
    return "no_score_anywhere"

def create_schema(conn):
    schema = "\n    CREATE TABLE IF NOT EXISTS matchiq_match_sources (\n        entity_type TEXT NOT NULL\n            CHECK(entity_type IN ('fixture', 'history')),\n        match_id TEXT NOT NULL,\n        source TEXT NOT NULL,\n        source_label TEXT NOT NULL,\n        external_id TEXT NOT NULL,\n        source_scope TEXT,\n        identifier_kind TEXT NOT NULL,\n        registered_at TEXT NOT NULL,\n        last_seen_at TEXT,\n        record_updated_at TEXT,\n        PRIMARY KEY(entity_type, source, external_id),\n        UNIQUE(entity_type, match_id, source)\n    );\n\n    CREATE INDEX IF NOT EXISTS idx_match_sources_match\n        ON matchiq_match_sources(entity_type, match_id);\n\n    CREATE INDEX IF NOT EXISTS idx_match_sources_external\n        ON matchiq_match_sources(source, external_id);\n\n    CREATE TABLE IF NOT EXISTS matchiq_match_observations (\n        id INTEGER PRIMARY KEY AUTOINCREMENT,\n        entity_type TEXT NOT NULL\n            CHECK(entity_type IN ('fixture', 'history')),\n        match_id TEXT NOT NULL,\n        source TEXT NOT NULL,\n        source_label TEXT NOT NULL,\n        external_id TEXT NOT NULL,\n        field_name TEXT NOT NULL,\n        value_json TEXT NOT NULL,\n        observed_at TEXT NOT NULL,\n        record_updated_at TEXT,\n        observation_kind TEXT NOT NULL DEFAULT 'baseline'\n            CHECK(observation_kind IN ('baseline', 'refresh'))\n    );\n\n    CREATE INDEX IF NOT EXISTS idx_match_observations_match\n        ON matchiq_match_observations(entity_type, match_id, field_name);\n\n    CREATE INDEX IF NOT EXISTS idx_match_observations_source\n        ON matchiq_match_observations(source, observed_at);\n\n    CREATE TABLE IF NOT EXISTS matchiq_match_conflicts (\n        id INTEGER PRIMARY KEY AUTOINCREMENT,\n        entity_type TEXT NOT NULL\n            CHECK(entity_type IN ('fixture', 'history')),\n        match_id TEXT NOT NULL,\n        field_name TEXT NOT NULL,\n        status TEXT NOT NULL DEFAULT 'open'\n            CHECK(status IN ('open', 'resolved', 'ignored')),\n        details_json TEXT NOT NULL,\n        detected_at TEXT NOT NULL,\n        resolved_at TEXT,\n        resolution_source TEXT,\n        resolution_value_json TEXT\n    );\n\n    CREATE INDEX IF NOT EXISTS idx_match_conflicts_status\n        ON matchiq_match_conflicts(status, entity_type, match_id);\n    "
    for statement in schema.split(';'):
        if statement.strip():
            conn.execute(statement)

def migrate_table(conn, table, entity_type):
    rows = [
        dict(row) for row in conn.execute(
            f'SELECT id, competition, home_team, away_team, kickoff, '
            f'home_score, away_score, data_source, updated_at FROM "{table}"'
        )
    ]

    clusters, invalid, ambiguous = cluster_rows(rows, entity_type)
    domain = "history" if entity_type == "history" else "fixture"
    priorities = (
        HISTORY_SOURCE_PRIORITY if domain == "history" else None
    )

    fields = (
        "competition", "home_team", "away_team",
        "kickoff", "home_score", "away_score",
    )

    stats = Counter()
    for cluster in clusters:
        master = master_row(cluster, domain)
        master_id = str(master["id"])
        grouped = len(cluster) > 1
        category = classify(cluster) if grouped else "single_source"

        if grouped:
            stats["groups"] += 1
            stats[category] += 1
            stats["observations_sources"] += len(cluster)

        for row in cluster:
            parsed_id = extract_source_identifier(row)
            if parsed_id is None:
                stats["identifiers_missing"] += 1
                continue

            conn.execute("""
                INSERT INTO matchiq_match_sources (
                    entity_type, match_id, source, source_label,
                    external_id, source_scope, identifier_kind,
                    registered_at, last_seen_at, record_updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                entity_type,
                master_id,
                parsed_id["source"],
                parsed_id["source_label"],
                parsed_id["external_id"],
                parsed_id.get("source_scope"),
                parsed_id["identifier_kind"],
                STAMP,
                STAMP,
                row.get("updated_at"),
            ))
            stats["source_links"] += 1

            # Preserve baseline observations only for multi-source groups.
            if grouped:
                for field in fields:
                    conn.execute("""
                        INSERT INTO matchiq_match_observations (
                            entity_type, match_id, source, source_label,
                            external_id, field_name, value_json,
                            observed_at, record_updated_at, observation_kind
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'baseline')
                    """, (
                        entity_type,
                        master_id,
                        parsed_id["source"],
                        parsed_id["source_label"],
                        parsed_id["external_id"],
                        field,
                        json.dumps(row.get(field), ensure_ascii=False),
                        STAMP,
                        row.get("updated_at"),
                    ))
                    stats["observations"] += 1

        if grouped:
            merged = merge_match_observations(
                cluster,
                priorities=priorities,
                entity_type=domain,
            )
            for conflict in merged["source_conflicts"]:
                conn.execute("""
                    INSERT INTO matchiq_match_conflicts (
                        entity_type, match_id, field_name, status,
                        details_json, detected_at
                    ) VALUES (?, ?, ?, 'open', ?, ?)
                """, (
                    entity_type,
                    master_id,
                    conflict["field"],
                    json.dumps(conflict, ensure_ascii=False),
                    STAMP,
                ))
                stats["conflict_fields"] += 1

    stats["rows"] = len(rows)
    stats["clusters"] = len(clusters)
    stats["invalid_rows"] = invalid
    stats["ambiguous_rows"] = ambiguous
    return stats


def table_snapshot(conn, table):
    digest = hashlib.sha256()
    count = 0
    for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY id'):
        payload = json.dumps(
            tuple(row), ensure_ascii=False, default=str,
            separators=(",", ":")
        )
        digest.update(payload.encode("utf-8"))
        digest.update(b"\n")
        count += 1
    return {"count": count, "sha256": digest.hexdigest()}


def snapshots(conn):
    return {
        table: table_snapshot(conn, table)
        for table in ("matches", "historical_matches")
    }


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate_migration(conn, fixture_stats, history_stats, before):
    # Les volumes d'origine doivent correspondre à la simulation validée.
    require(before["matches"]["count"] == 3296,
            "Le nombre de matchs a changé : relancer l'audit et la simulation.")
    require(before["historical_matches"]["count"] == 28851,
            "Le nombre de résultats historiques a changé : relancer l'audit et la simulation.")

    expected = {
        "fixture": {
            "rows": 3296, "clusters": 3160, "source_links": 3296,
            "groups": 134, "conflict": 5, "enrichable": 26,
            "concordant": 12, "no_score_anywhere": 91,
            "observations": 1620, "conflict_fields": 12,
        },
        "history": {
            "rows": 28851, "clusters": 28831, "source_links": 28851,
            "groups": 20, "concordant": 20,
            "observations": 240, "conflict_fields": 0,
        },
    }

    for label, stats in (
        ("fixture", fixture_stats),
        ("history", history_stats),
    ):
        for key, value in expected[label].items():
            require(
                stats.get(key, 0) == value,
                f"Statistique inattendue pour {label}.{key}: "
                f"{stats.get(key, 0)} au lieu de {value}",
            )

        require(stats.get("identifiers_missing", 0) == 0,
                f"Identifiants fournisseur manquants pour {label}.")
        require(stats.get("invalid_rows", 0) == 0,
                f"Lignes invalides pour {label}.")
        require(stats.get("ambiguous_rows", 0) == 0,
                f"Groupes ambigus pour {label}.")

    counts = {}
    for table in (
        "matchiq_match_sources",
        "matchiq_match_observations",
        "matchiq_match_conflicts",
    ):
        counts[table] = conn.execute(
            f'SELECT COUNT(*) FROM "{table}"'
        ).fetchone()[0]

    require(counts["matchiq_match_sources"] == 32147,
            "Nombre de liens de provenance incorrect.")
    require(counts["matchiq_match_observations"] == 1860,
            "Nombre d'observations incorrect.")
    require(counts["matchiq_match_conflicts"] == 12,
            "Nombre de conflits incorrect.")

    duplicate_ids = conn.execute("""
        SELECT COUNT(*) FROM (
            SELECT entity_type, source, external_id
            FROM matchiq_match_sources
            GROUP BY entity_type, source, external_id
            HAVING COUNT(*) > 1
        )
    """).fetchone()[0]
    require(duplicate_ids == 0,
            "Des identifiants fournisseur sont dupliqués.")

    duplicate_match_sources = conn.execute("""
        SELECT COUNT(*) FROM (
            SELECT entity_type, match_id, source
            FROM matchiq_match_sources
            GROUP BY entity_type, match_id, source
            HAVING COUNT(*) > 1
        )
    """).fetchone()[0]
    require(duplicate_match_sources == 0,
            "Un match possède plusieurs liens pour la même source.")

    orphan_observations = conn.execute("""
        SELECT COUNT(*)
        FROM matchiq_match_observations o
        LEFT JOIN matchiq_match_sources s
          ON s.entity_type = o.entity_type
         AND s.match_id = o.match_id
         AND s.source = o.source
         AND s.external_id = o.external_id
        WHERE s.match_id IS NULL
    """).fetchone()[0]
    require(orphan_observations == 0,
            "Certaines observations n'ont pas de lien fournisseur.")

    conflict_breakdown = {
        (row["entity_type"], row["field_name"]): row["total"]
        for row in conn.execute("""
            SELECT entity_type, field_name, COUNT(*) AS total
            FROM matchiq_match_conflicts
            GROUP BY entity_type, field_name
        """)
    }
    require(conflict_breakdown == {
        ("fixture", "away_score"): 5,
        ("fixture", "home_score"): 3,
        ("fixture", "kickoff"): 4,
    }, f"Répartition des conflits inattendue : {conflict_breakdown}")

    # Les données existantes doivent être strictement inchangées.
    after = snapshots(conn)
    require(after == before,
            "Les tables originales ont changé pendant la migration.")

    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    require(integrity == "ok",
            f"Échec du contrôle d'intégrité SQLite : {integrity}")

    return counts, conflict_breakdown


def open_readonly(path):
    return sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)


def create_backup(db_path, backup_dir):
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"multisource_pre_migration_{stamp}.sqlite3"

    src = open_readonly(db_path)
    dst = sqlite3.connect(str(backup_path))
    try:
        src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        require(result == "ok", "La sauvegarde fraîche n'est pas intègre.")
        dst.commit()
    finally:
        src.close()
        dst.close()

    return backup_path


def run_migration(db_path, dry_run, backup_dir):
    temp_path = None
    backup_path = None

    if dry_run:
        fd, name = tempfile.mkstemp(
            prefix="matchiq_provenance_safe_dryrun_",
            suffix=".db",
        )
        os.close(fd)
        temp_path = Path(name)
        target_path = temp_path

        src = open_readonly(db_path)
        target = sqlite3.connect(str(target_path), isolation_level=None)
        try:
            src.backup(target)
        finally:
            src.close()
    else:
        # Sauvegarde avant toute écriture.
        backup_path = create_backup(db_path, backup_dir)
        target_path = db_path
        target = sqlite3.connect(
            str(target_path), timeout=30, isolation_level=None
        )

    target.row_factory = sqlite3.Row
    target.execute("PRAGMA busy_timeout=30000")

    try:
        # Verrou d'écriture acquis avant les contrôles et les insertions.
        target.execute("BEGIN IMMEDIATE")

        existing = {
            row["name"] for row in target.execute("""
                SELECT name FROM sqlite_master
                WHERE type='table'
            """)
        }
        target_tables = {
            "matchiq_match_sources",
            "matchiq_match_observations",
            "matchiq_match_conflicts",
        }
        require(
            not (existing & target_tables),
            "Une ou plusieurs tables de migration existent déjà. "
            "Arrêt sans modification.",
        )

        before = snapshots(target)

        # Si la base a changé depuis la sauvegarde, ne rien appliquer.
        if backup_path is not None:
            backup_conn = open_readonly(backup_path)
            try:
                require(
                    snapshots(backup_conn) == before,
                    "La base a changé entre la sauvegarde et le verrouillage. "
                    "Arrêt : refaire une sauvegarde et une simulation.",
                )
            finally:
                backup_conn.close()

        create_schema(target)

        fixture_stats = migrate_table(target, "matches", "fixture")
        history_stats = migrate_table(
            target, "historical_matches", "history"
        )

        counts, conflict_breakdown = validate_migration(
            target, fixture_stats, history_stats, before
        )

        # Commit seulement après validation complète.
        target.commit()

    except Exception:
        if target.in_transaction:
            target.rollback()
        target.close()
        raise

    target.close()

    # Vérification après commit, en lecture seule.
    check = open_readonly(target_path)
    try:
        integrity_after = check.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]
        require(integrity_after == "ok",
                "Intégrité après COMMIT incorrecte.")

        require(snapshots(check) == before,
                "Les tables sources ne correspondent plus après COMMIT.")

        for table, expected_count in (
            ("matches", 3296),
            ("historical_matches", 28851),
        ):
            actual = check.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0]
            require(actual == expected_count,
                    f"Le nombre de lignes de {table} a changé.")
    finally:
        check.close()

    print("\n========== MIGRATION VALIDÉE ==========")
    print("Mode :", "SIMULATION (copie temporaire)" if dry_run else "PRODUCTION")
    print("Base :", target_path)
    if backup_path:
        print("Sauvegarde :", backup_path)
    print("Intégrité :", integrity_after)

    print("\nTables ajoutées :")
    for table, count in counts.items():
        print(f"  {table}: {count}")

    print("\nConflits :")
    for key, count in sorted(conflict_breakdown.items()):
        print(f"  {key[0]} / {key[1]} : {count}")

    print("\nTables originales inchangées :")
    for table, info in before.items():
        print(f"  {table}: {info['count']} lignes")

    if dry_run:
        print("\nSimulation terminée. La base de production est intacte.")
    else:
        print("\nMigration de production terminée avec succès.")


def main():
    parser = argparse.ArgumentParser(
        description="Migration transactionnelle de provenance MatchIQ."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Appliquer réellement la migration. Sans cette option : simulation.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=LIVE_DB,
        help="Chemin de la base SQLite.",
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=Path.home() / ".matchiq-backups",
    )
    args = parser.parse_args()

    db_path = args.db.resolve()
    require(db_path.is_file(), f"Base SQLite introuvable : {db_path}")

    print("Base ciblée :", db_path)
    print("Mode :", "PRODUCTION" if args.apply else "SIMULATION")

    run_migration(
        db_path,
        dry_run=not args.apply,
        backup_dir=args.backup_dir,
    )


if __name__ == "__main__":
    main()
