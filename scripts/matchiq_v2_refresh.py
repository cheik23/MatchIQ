"""Actualisation MatchIQ 2.0 (CLI). Voir `backend/app/v2/refresh.py`.

Exemples :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_refresh --job all
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v2_refresh --job results --dry-run
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from backend.app.v2.db import connect
from backend.app.v2.refresh import JOBS, run_refresh, staleness


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--job", default="all",
                        choices=["all", *JOBS.keys(), "staleness"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    conn = connect(Path(args.db))
    conn.row_factory = __import__("sqlite3").Row
    if args.job == "staleness":
        print(json.dumps(staleness(conn), indent=1, ensure_ascii=False))
        conn.close()
        return 0

    result = run_refresh(
        conn,
        jobs=None if args.job == "all" else [args.job],
        dry_run=args.dry_run,
        force=args.force,
        db_path=str(Path(args.db)),
    )
    print(json.dumps(result, indent=1, ensure_ascii=False, default=str))
    errors = [j for j, v in result.get("jobs", {}).items() if v.get("status") == "error"]
    conn.close()
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
