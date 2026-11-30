"""Résolution d'identité MatchIQ 3.1 (CLI, sans réseau)."""
from __future__ import annotations

import argparse
import json
import sqlite3

from backend.app.v3.identity import (
    identity_summary,
    resolve_entity_queue,
    resolve_fixture_identities,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--queue", action="store_true")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        print(json.dumps(resolve_fixture_identities(conn), ensure_ascii=False, indent=2))
        if args.queue:
            print(json.dumps(resolve_entity_queue(conn), ensure_ascii=False, indent=2))
        print(json.dumps(identity_summary(conn), ensure_ascii=False, indent=2))
        print(json.dumps({"integrity": conn.execute("PRAGMA integrity_check").fetchone()[0]}))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
