#!/usr/bin/env python3
"""Consolidation contrôlée de 14 doublons ESPN / OpenFootball.

Mode par défaut : simulation en lecture seule.
L'écriture nécessite explicitement --apply.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from backend.app.match_identity import normalize_source, same_fixture


BASE_FIELDS = (
    "competition",
    "home_team",
    "away_team",
    "kickoff",
    "home_score",
    "away_score",
)

# Identifiant maître ESPN, doublon OpenFootball,
# identifiant externe ESPN, identifiant externe OpenFootball.
PAIRS = [
    ("espn-fra.1-401876407", "openfootball:4f19dd5193cd52423b7d",
     "fra.1:401876407", "4f19dd5193cd52423b7d"),
    ("espn-ita.1-401874782", "openfootball:fbb3b9c7fad3a6cd40c3",
     "ita.1:401874782", "fbb3b9c7fad3a6cd40c3"),
    ("espn-ita.1-401874791", "openfootball:6a491893c2ee5ad49913",
     "ita.1:401874791", "6a491893c2ee5ad49913"),
    ("espn-ita.1-401874811", "openfootball:1aabf41f897b187f8e2c",
     "ita.1:401874811", "1aabf41f897b187f8e2c"),
    ("espn-ita.1-401874815", "openfootball:1c56223090054d3ac51c",
     "ita.1:401874815", "1c56223090054d3ac51c"),
    ("espn-ita.1-401874949", "openfootball:955c5998ed86640fc6d7",
     "ita.1:401874949", "955c5998ed86640fc6d7"),
    ("espn-ita.1-401874968", "openfootball:c9216177f7afeec32d04",
     "ita.1:401874968", "c9216177f7afeec32d04"),
    ("espn-ita.1-401874983", "openfootball:78077795be046e125fcb",
     "ita.1:401874983", "78077795be046e125fcb"),
    ("espn-ned.1-401875554", "openfootball:c055f93ab6bdb67c41c5",
     "ned.1:401875554", "c055f93ab6bdb67c41c5"),
    ("espn-ned.1-401875555", "openfootball:8547b31ca6990b48f824",
     "ned.1:401875555", "8547b31ca6990b48f824"),
    ("espn-ned.1-401875556", "openfootball:bfe3591fc75ac1f01d29",
     "ned.1:401875556", "bfe3591fc75ac1f01d29"),
    ("espn-ned.1-401875558", "openfootball:bf593874f96bd9747171",
     "ned.1:401875558", "bf593874f96bd9747171"),
    ("espn-ned.1-401875559", "openfootball:446603e7fcf6654d9993",
     "ned.1:401875559", "446603e7fcf6654d9993"),
    ("espn-por.1-401885406", "openfootball:ae2f06152eb83d0a4bf1",
     "por.1:401885406", "ae2f06152eb83d0a4bf1"),
]


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def rows(con, sql, params=()):
    return [dict(row) for row in con.execute(sql, params).fetchall()]


def one(con, sql, params=()):
    result = con.execute(sql, params).fetchone()
    return dict(result) if result is not None else None


def integrity_check(con):
    result = con.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        raise RuntimeError(f"Échec integrity_check : {result}")
    return result


def scan_identifier_references(con, identifiers):
    """Seuls matches.id et match_sources.match_id sont autorisés."""
    tables = rows(
        con,
        """
        SELECT name FROM sqlite_master
        WHERE type='table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
        """,
    )

    unexpected = []
    expected_seen = set()

    for table_row in tables:
        table = table_row["name"]
        table_sql = quote(table)
        columns = rows(con, f"PRAGMA table_info({table_sql})")

        for column_row in columns:
            column = column_row["name"]
            column_sql = quote(column)

            for identifier in identifiers:
                count = con.execute(
                    f"""
                    SELECT COUNT(*) FROM {table_sql}
                    WHERE instr(CAST({column_sql} AS TEXT), ?) > 0
                    """,
                    (identifier,),
                ).fetchone()[0]

                if not count:
                    continue

                if table == "matches" and column == "id" and count == 1:
                    expected_seen.add((identifier, "matches.id"))
                elif (
                    table == "matchiq_match_sources"
                    and column == "match_id"
                    and count == 1
                ):
                    expected_seen.add(
                        (identifier, "matchiq_match_sources.match_id")
                    )
                else:
                    unexpected.append(
                        (table, column, identifier, count)
                    )

    for identifier in identifiers:
        if (identifier, "matches.id") not in expected_seen:
            unexpected.append(
                ("matches", "id", identifier, "référence attendue absente")
            )
        if (
            identifier,
            "matchiq_match_sources.match_id",
        ) not in expected_seen:
            unexpected.append(
                (
                    "matchiq_match_sources",
                    "match_id",
                    identifier,
                    "lien attendu absent",
                )
            )

    if unexpected:
        details = "\n".join(str(item) for item in unexpected[:40])
        raise RuntimeError(
            "Références supplémentaires ou inattendues détectées :\n"
            + details
        )


def validate(con):
    integrity_check(con)

    required_tables = {
        "matches",
        "matchiq_match_sources",
        "matchiq_match_observations",
        "matchiq_match_conflicts",
        "match_score_audit",
        "matchiq_odds_cache",
    }
    present = {
        row["name"]
        for row in rows(
            con,
            "SELECT name FROM sqlite_master WHERE type='table'",
        )
    }
    missing = required_tables - present
    if missing:
        raise RuntimeError(f"Tables manquantes : {sorted(missing)}")

    identifiers = sorted({
        identifier
        for master, duplicate, _, _ in PAIRS
        for identifier in (master, duplicate)
    })

    match_count_before = con.execute(
        "SELECT COUNT(*) FROM matches"
    ).fetchone()[0]
    source_count_before = con.execute(
        "SELECT COUNT(*) FROM matchiq_match_sources"
    ).fetchone()[0]
    observation_count_before = con.execute(
        "SELECT COUNT(*) FROM matchiq_match_observations"
    ).fetchone()[0]

    all_matches = rows(con, "SELECT * FROM matches")
    match_by_id = {row["id"]: row for row in all_matches}

    if len(match_by_id) != len(all_matches):
        raise RuntimeError("Identifiants maîtres dupliqués.")

    plans = []

    for master_id, duplicate_id, espn_external, openfootball_external in PAIRS:
        master = match_by_id.get(master_id)
        duplicate = match_by_id.get(duplicate_id)

        if master is None or duplicate is None:
            raise RuntimeError(
                f"Match absent : {master_id} ou {duplicate_id}"
            )

        if normalize_source(master.get("data_source")) != "espn":
            raise RuntimeError(f"Le maître n'est pas ESPN : {master_id}")

        if normalize_source(duplicate.get("data_source")) != "openfootball":
            raise RuntimeError(
                f"Le doublon n'est pas OpenFootball : {duplicate_id}"
            )

        if not same_fixture(master, duplicate):
            raise RuntimeError(
                f"Identité de rencontre non confirmée : {master_id}"
            )

        # Pour cette migration précise, les heures doivent être identiques.
        if master.get("kickoff") != duplicate.get("kickoff"):
            raise RuntimeError(
                f"Horaires différents : {master_id} / {duplicate_id}"
            )

        if (
            master.get("home_score") != duplicate.get("home_score")
            or master.get("away_score") != duplicate.get("away_score")
        ):
            raise RuntimeError(
                f"Scores différents : {master_id} / {duplicate_id}"
            )

        # Il ne doit exister que ces deux maîtres pour cette rencontre.
        candidates = [
            row["id"] for row in all_matches
            if same_fixture(master, row)
        ]
        if set(candidates) != {master_id, duplicate_id}:
            raise RuntimeError(
                f"Autres maîtres candidats pour {master_id} : {candidates}"
            )

        master_links = rows(
            con,
            """
            SELECT * FROM matchiq_match_sources
            WHERE entity_type='fixture' AND match_id=?
            """,
            (master_id,),
        )
        duplicate_links = rows(
            con,
            """
            SELECT * FROM matchiq_match_sources
            WHERE entity_type='fixture' AND match_id=?
            """,
            (duplicate_id,),
        )

        if (
            len(master_links) != 1
            or normalize_source(master_links[0]["source"]) != "espn"
            or master_links[0]["external_id"] != espn_external
        ):
            raise RuntimeError(
                f"Liens ESPN inattendus pour {master_id} : {master_links}"
            )

        if (
            len(duplicate_links) != 1
            or normalize_source(duplicate_links[0]["source"]) != "openfootball"
            or duplicate_links[0]["external_id"] != openfootball_external
        ):
            raise RuntimeError(
                f"Liens OpenFootball inattendus pour {duplicate_id} : "
                f"{duplicate_links}"
            )

        collision = con.execute(
            """
            SELECT COUNT(*) FROM matchiq_match_sources
            WHERE entity_type='fixture'
              AND match_id=?
              AND source='openfootball'
            """,
            (master_id,),
        ).fetchone()[0]
        if collision:
            raise RuntimeError(
                f"Le maître possède déjà un lien OpenFootball : {master_id}"
            )

        for table in (
            "matchiq_match_observations",
            "matchiq_match_conflicts",
            "match_score_audit",
        ):
            count = con.execute(
                f"SELECT COUNT(*) FROM {quote(table)} WHERE match_id IN (?, ?)",
                (master_id, duplicate_id),
            ).fetchone()[0]
            if count:
                raise RuntimeError(
                    f"{table} contient déjà {count} ligne(s) pour "
                    f"{master_id} / {duplicate_id}"
                )

        odds_count = con.execute(
            """
            SELECT COUNT(*) FROM matchiq_odds_cache
            WHERE match_id IN (?, ?) OR fixture_id IN (?, ?)
            """,
            (master_id, duplicate_id, master_id, duplicate_id),
        ).fetchone()[0]
        if odds_count:
            raise RuntimeError(
                f"Cache de cotes présent pour {master_id} / {duplicate_id}"
            )

        plans.append({
            "master": master,
            "duplicate": duplicate,
            "espn_link": master_links[0],
            "openfootball_link": duplicate_links[0],
        })

    scan_identifier_references(con, identifiers)

    return {
        "plans": plans,
        "match_count_before": match_count_before,
        "source_count_before": source_count_before,
        "observation_count_before": observation_count_before,
        "identifiers": identifiers,
    }


def make_backup(db_path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    destination = backup_dir / f"matchiq_before_duplicate_merge_{stamp}.sqlite3"

    suffix = 1
    while destination.exists():
        destination = backup_dir / (
            f"matchiq_before_duplicate_merge_{stamp}_{suffix}.sqlite3"
        )
        suffix += 1

    source = sqlite3.connect(str(db_path), timeout=30)
    target = sqlite3.connect(str(destination))
    try:
        integrity_check(source)
        source.backup(target)
        integrity_check(target)
    finally:
        target.close()
        source.close()

    return destination


def print_plan(plan):
    print("\n========== SIMULATION DE CONSOLIDATION ==========")
    print("Paires validées :", len(plan["plans"]))

    for number, item in enumerate(plan["plans"], 1):
        master = item["master"]
        duplicate = item["duplicate"]
        print(
            f"{number:02d}. {master['home_team']} – {master['away_team']}"
        )
        print("    Conserver :", master["id"])
        print("    Supprimer :", duplicate["id"])
        print("    Coup d'envoi :", master["kickoff"])
        print("    Sources : ESPN + OpenFootball")

    pairs = len(plan["plans"])
    observation_rows = pairs * len(BASE_FIELDS) * 2

    print("\n========== VOLUMÉTRIE ==========")
    print("Matches avant :", plan["match_count_before"])
    print("Matches après :", plan["match_count_before"] - pairs)
    print("Liens fournisseurs avant :", plan["source_count_before"])
    print("Liens fournisseurs après :", plan["source_count_before"])
    print("Observations avant :", plan["observation_count_before"])
    print(
        "Observations baseline à créer :",
        observation_rows,
        "(6 champs × 2 sources × 14 matchs)",
    )
    print(
        "Observations après :",
        plan["observation_count_before"] + observation_rows,
    )
    print("Conflits à déplacer :", 0)
    print("Lignes de cotes à modifier :", 0)
    print("Audit de scores à modifier :", 0)
    print("\nSimulation valide. AUCUNE MODIFICATION EFFECTUÉE.")


def apply_plan(db_path: Path, backup_dir: Path):
    # Une première validation avant la sauvegarde.
    check = sqlite3.connect(
        f"file:{db_path.as_posix()}?mode=ro",
        uri=True,
    )
    check.row_factory = sqlite3.Row
    try:
        validate(check)
    finally:
        check.close()

    backup_path = make_backup(db_path, backup_dir)
    print("Sauvegarde créée :", backup_path)

    con = sqlite3.connect(str(db_path), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA foreign_keys=ON")

    try:
        con.execute("BEGIN IMMEDIATE")

        # Revalidation sous verrou, juste avant les premières écritures.
        plan = validate(con)
        inserted_observations = 0
        moved_links = 0
        deleted_matches = 0

        for item in plan["plans"]:
            master = item["master"]
            duplicate = item["duplicate"]
            espn_link = item["espn_link"]
            openfootball_link = item["openfootball_link"]

            # Conserver une observation baseline propre à chaque fournisseur.
            for source_row, link in (
                (master, espn_link),
                (duplicate, openfootball_link),
            ):
                observed_at = (
                    link.get("registered_at")
                    or datetime.now(timezone.utc).isoformat()
                )
                record_updated_at = (
                    link.get("record_updated_at")
                    or source_row.get("updated_at")
                )

                for field in BASE_FIELDS:
                    value_json = json.dumps(
                        source_row.get(field),
                        ensure_ascii=False,
                        separators=(",", ":"),
                        default=str,
                    )

                    con.execute(
                        """
                        INSERT INTO matchiq_match_observations (
                            entity_type, match_id, source, source_label,
                            external_id, field_name, value_json,
                            observed_at, record_updated_at, observation_kind
                        )
                        VALUES (
                            'fixture', ?, ?, ?, ?, ?, ?, ?, ?, 'baseline'
                        )
                        """,
                        (
                            master["id"],
                            link["source"],
                            link["source_label"],
                            link["external_id"],
                            field,
                            value_json,
                            observed_at,
                            record_updated_at,
                        ),
                    )
                    inserted_observations += 1

            # Le lien OpenFootball rejoint le maître ESPN.
            cursor = con.execute(
                """
                UPDATE matchiq_match_sources
                SET match_id=?
                WHERE entity_type='fixture'
                  AND match_id=?
                  AND source='openfootball'
                  AND external_id=?
                """,
                (
                    master["id"],
                    duplicate["id"],
                    openfootball_link["external_id"],
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(
                    f"Transfert du lien OpenFootball impossible : "
                    f"{duplicate['id']}"
                )
            moved_links += cursor.rowcount

            # Le doublon n'est supprimé qu'après le transfert et l'archivage.
            cursor = con.execute(
                "DELETE FROM matches WHERE id=?",
                (duplicate["id"],),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(
                    f"Suppression du doublon impossible : {duplicate['id']}"
                )
            deleted_matches += cursor.rowcount

        expected_matches = plan["match_count_before"] - len(PAIRS)
        expected_sources = plan["source_count_before"]
        expected_observations = (
            plan["observation_count_before"]
            + len(PAIRS) * len(BASE_FIELDS) * 2
        )

        actual_matches = con.execute(
            "SELECT COUNT(*) FROM matches"
        ).fetchone()[0]
        actual_sources = con.execute(
            "SELECT COUNT(*) FROM matchiq_match_sources"
        ).fetchone()[0]
        actual_observations = con.execute(
            "SELECT COUNT(*) FROM matchiq_match_observations"
        ).fetchone()[0]

        if actual_matches != expected_matches:
            raise RuntimeError("Nombre final de matchs inattendu.")
        if actual_sources != expected_sources:
            raise RuntimeError("Nombre final de liens inattendu.")
        if actual_observations != expected_observations:
            raise RuntimeError("Nombre final d'observations inattendu.")
        if moved_links != len(PAIRS) or deleted_matches != len(PAIRS):
            raise RuntimeError("Nombre d'opérations différent de 14.")

        for master_id, duplicate_id, espn_external, of_external in PAIRS:
            if con.execute(
                "SELECT 1 FROM matches WHERE id=?",
                (duplicate_id,),
            ).fetchone():
                raise RuntimeError(
                    f"Le doublon existe encore : {duplicate_id}"
                )

            master_links = rows(
                con,
                """
                SELECT source, external_id
                FROM matchiq_match_sources
                WHERE entity_type='fixture' AND match_id=?
                ORDER BY source
                """,
                (master_id,),
            )
            expected_links = sorted([
                ("espn", espn_external),
                ("openfootball", of_external),
            ])
            actual_links = sorted(
                (normalize_source(link["source"]), link["external_id"])
                for link in master_links
            )
            if actual_links != expected_links:
                raise RuntimeError(
                    f"Liens finaux incorrects pour {master_id}: "
                    f"{actual_links}"
                )

            for source, external_id in expected_links:
                count = con.execute(
                    """
                    SELECT COUNT(*) FROM matchiq_match_observations
                    WHERE entity_type='fixture' AND match_id=?
                      AND source=? AND external_id=?
                    """,
                    (master_id, source, external_id),
                ).fetchone()[0]
                if count != len(BASE_FIELDS):
                    raise RuntimeError(
                        f"Observations incomplètes pour {master_id}/{source}: "
                        f"{count}"
                    )

        integrity_check(con)
        con.execute("COMMIT")

        # Contrôle après validation de la transaction.
        integrity_check(con)

        print("\n========== CONSOLIDATION EFFECTUÉE ==========")
        print("Matchs supprimés comme doublons :", deleted_matches)
        print("Liens fournisseurs transférés :", moved_links)
        print("Observations baseline créées :", inserted_observations)
        print("Intégrité SQLite : OK")
        print("Sauvegarde :", backup_path)

    except Exception:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def main():
    parser = argparse.ArgumentParser(
        description="Consolidation protégée des doublons ESPN/OpenFootball."
    )
    parser.add_argument(
        "--db",
        default="backend/matchiq.sqlite3",
        help="Chemin de la base SQLite.",
    )
    parser.add_argument(
        "--backup-dir",
        default=str(Path.home() / ".matchiq-backups"),
        help="Dossier des sauvegardes avant écriture.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulation en lecture seule (mode par défaut).",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Appliquer réellement la consolidation.",
    )
    args = parser.parse_args()

    db_path = Path(args.db).expanduser().resolve()
    backup_dir = Path(args.backup_dir).expanduser().resolve()

    if not db_path.is_file():
        raise FileNotFoundError(f"Base introuvable : {db_path}")

    if args.apply:
        print("Mode : APPLICATION RÉELLE")
        apply_plan(db_path, backup_dir)
    else:
        print("Mode : SIMULATION EN LECTURE SEULE")
        con = sqlite3.connect(
            f"file:{db_path.as_posix()}?mode=ro",
            uri=True,
        )
        con.row_factory = sqlite3.Row
        try:
            plan = validate(con)
            print_plan(plan)
        finally:
            con.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\nERREUR : {exc}", file=sys.stderr)
        sys.exit(1)
