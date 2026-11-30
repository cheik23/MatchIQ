"""Préchauffe le cache des décisions à venir.

Usage :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_warm_cache --limit 8 --ttl 900
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from backend.app.v4.decisions import get_upcoming


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--competition", default=None)
    parser.add_argument("--ttl", type=int, default=900)
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        payload = get_upcoming(
            conn,
            limit=args.limit,
            competition=args.competition,
            ttl_seconds=args.ttl,
            refresh=True,
        )
    finally:
        conn.close()
    print(json.dumps({
        "evaluated": payload.get("evaluated"),
        "skipped": payload.get("skipped"),
        "cache": payload.get("cache"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())