"""Remonte en conflit ouvert les scores divergents non encore signalés.

Le détecteur de conflits compare les observations *entre fournisseurs* pour un
même match canonique. Il ne voit donc pas une révision de score provenant d'une
seule source : le match garde l'ancien score, la nouvelle observation est
ignorée, et aucune ligne `matchiq_match_conflicts` n'est créée alors que deux
scores incompatibles coexistent dans `matches`.

Ce script ne tranche rien et ne modifie aucun score. Il ouvre, pour chaque
rencontre concernée, une ligne de conflit `home_score` / `away_score` avec les
valeurs observées et leurs horodatages, afin que la contradiction reste
visible et qu'elle ne soit jamais absorbée silencieusement.

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_escalate_conflicts
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_escalate_conflicts --apply
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone

from scripts.matchiq_v4_reconcile import audit


def _observations(conn: sqlite3.Connection, match_id: str, field: str) -> list[dict]:
    rows = conn.execute(
        "SELECT source, value_json, observed_at, observation_kind "
        "FROM matchiq_match_observations WHERE match_id=? AND field_name=? "
        "ORDER BY observed_at",
        (match_id, field),
    ).fetchall()
    return [
        {
            "source": row[0],
            "value": json.loads(row[1]) if row[1] is not None else None,
            "observed_at": row[2],
            "kind": row[3],
        }
        for row in rows
    ]


def plan(conn: sqlite3.Connection, now: datetime) -> dict:
    report = audit(conn, now=now)
    groups = [
        group for group in report["duplicate_groups"]
        if group["score_state"] == "conflicting"
    ]
    open_conflicts = {
        (str(row["match_id"]), row["field_name"])
        for row in conn.execute(
            "SELECT match_id, field_name FROM matchiq_match_conflicts WHERE status='open'"
        )
    }
    actions: list[dict] = []
    for group in groups:
        ids = [str(item) for item in group["ids"]]
        if any((match_id, field) in open_conflicts for match_id in ids
               for field in ("home_score", "away_score")):
            continue
        for match_id in ids:
            row = conn.execute(
                "SELECT home_score, away_score, data_source, updated_at "
                "FROM matches WHERE id=?",
                (match_id,),
            ).fetchone()
            if row is None or (row[0] is None and row[1] is None):
                continue
            for index, field in enumerate(("home_score", "away_score")):
                if row[index] is None:
                    continue
                observations = [
                    {"source": row[2] or "matches", "value": row[index],
                     "observed_at": row[3], "kind": "stored"}
                ]
                for other_id in ids:
                    if other_id == match_id:
                        continue
                    other = conn.execute(
                        f"SELECT {field}, data_source, updated_at FROM matches WHERE id=?",
                        (other_id,),
                    ).fetchone()
                    if other is not None and other[0] is not None:
                        observations.append({
                            "source": other[1] or "matches",
                            "value": other[0],
                            "observed_at": other[2],
                            "kind": "other_fixture_row",
                            "match_id": other_id,
                        })
                observations.extend(_observations(conn, match_id, field))
                actions.append({
                    "match_id": match_id,
                    "field": field,
                    "identity": group["identity"],
                    "stored_value": row[index],
                    "observations": observations,
                })
    return {
        "generated_at": now.isoformat(),
        "conflicting_groups": len(groups),
        "actions": actions,
        "note": (
            "Aucun score n'est modifié. Chaque action ouvre un conflit ouvert "
            "avec les valeurs et horodatages observés, pour quarantaine."
        ),
    }


def apply(conn: sqlite3.Connection, actions: list[dict], now: datetime) -> int:
    inserted = 0
    for action in actions:
        existing = conn.execute(
            "SELECT 1 FROM matchiq_match_conflicts WHERE match_id=? AND field_name=? "
            "AND status='open'",
            (action["match_id"], action["field"]),
        ).fetchone()
        if existing:
            continue
        conn.execute(
            "INSERT INTO matchiq_match_conflicts"
            "(entity_type, match_id, field_name, status, details_json, detected_at) "
            "VALUES ('fixture', ?, ?, 'open', ?, ?)",
            (
                action["match_id"],
                action["field"],
                json.dumps(
                    {
                        "field": action["field"],
                        "origin": "duplicate_group_score_divergence",
                        "identity": action["identity"],
                        "stored_value": action["stored_value"],
                        "observations": action["observations"],
                    },
                    ensure_ascii=False,
                ),
                now.isoformat(),
            ),
        )
        inserted += 1
    return inserted


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        report = plan(conn, now)
        if args.apply:
            report["inserted"] = apply(conn, report["actions"], now)
            conn.commit()
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
