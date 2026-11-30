"""Initialise le socle MatchIQ 2.0 sur une base SQLite existante.

Usage :
    python -m scripts.matchiq_v2_init                 # base réelle, additive
    python -m scripts.matchiq_v2_init --db /tmp/x.sqlite3 --report /tmp/r.json

Le script est idempotent. Il ne supprime ni ne réécrit aucune table existante.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from backend.app.v2 import V2_VERSION
from backend.app.v2.db import connect
from backend.app.v2.player_registry import (
    PlayerRegistry, link_memberships, player_coverage, sync_positions,
)
from backend.app.v2.schema import backfill_registry, ensure_v2_schema, registry_counts

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = Path(os.environ.get("MATCHIQ_DB_PATH", ROOT / "backend" / "matchiq.sqlite3"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--report", default="")
    args = parser.parse_args()
    db = Path(args.db).expanduser()

    with connect(db) as conn:
        schema = ensure_v2_schema(conn)
        backfill = backfill_registry(conn)
        positions = sync_positions(conn)
        memberships = link_memberships(conn, PlayerRegistry.from_db(conn))
        coverage = player_coverage(conn)
        counts = registry_counts(conn)

    report = {
        "version": V2_VERSION,
        "database": str(db),
        "schema": schema,
        "backfill": backfill,
        "positions": positions,
        "memberships": memberships,
        "player_coverage": coverage,
        "counts": counts,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
