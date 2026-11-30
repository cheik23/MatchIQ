"""Met en quarantaine les rencontres futures qui portent déjà un score.

Aucun score n'est supprimé ni modifié : une ligne de conflit ouverte est
ajoutée pour rendre l'incohérence visible et empêcher son usage silencieux.
Idempotent. Dry-run par défaut.

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_quarantine_future_scores
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_quarantine_future_scores --apply
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone

REASON = "future_match_with_score"


def find_suspects(conn: sqlite3.Connection, now: datetime) -> list[dict]:
    rows = conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, "
        "data_source FROM matches WHERE kickoff > ? AND home_score IS NOT NULL "
        "ORDER BY kickoff",
        (now.isoformat(),),
    ).fetchall()
    return [
        {
            "match_id": row[0],
            "competition": row[1],
            "home_team": row[2],
            "away_team": row[3],
            "kickoff": row[4],
            "score": f"{row[5]}-{row[6]}",
            "data_source": row[7],
        }
        for row in rows
    ]


def quarantine(conn: sqlite3.Connection, now: datetime, *, apply: bool) -> dict:
    suspects = find_suspects(conn, now)
    existing = {
        row[0] for row in conn.execute(
            "SELECT match_id FROM matchiq_match_conflicts "
            "WHERE field_name='score' AND status='open' AND details_json LIKE ?",
            (f'%"{REASON}"%',),
        )
    }
    pending = [item for item in suspects if item["match_id"] not in existing]
    inserted = 0
    if apply:
        with conn:
            for item in pending:
                conn.execute(
                    "INSERT INTO matchiq_match_conflicts "
                    "(entity_type, match_id, field_name, status, details_json, detected_at) "
                    "VALUES ('fixture', ?, 'score', 'open', ?, ?)",
                    (
                        item["match_id"],
                        json.dumps({
                            "reason": REASON,
                            "kickoff": item["kickoff"],
                            "score": item["score"],
                            "source": item["data_source"],
                            "rule": (
                                "Un score ne peut pas exister avant le coup d'envoi. "
                                "Le score est conservé tel quel mais ne doit pas servir "
                                "de résultat ni de variable d'entrée."
                            ),
                        }, ensure_ascii=False),
                        now.isoformat(),
                    ),
                )
                inserted += 1
    return {
        "apply": apply,
        "suspects": len(suspects),
        "already_quarantined": len(suspects) - len(pending),
        "inserted": inserted,
        "items": [{**item, "status": "quarantined"} for item in pending],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        report = quarantine(conn, datetime.now(timezone.utc), apply=args.apply)
    finally:
        conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
