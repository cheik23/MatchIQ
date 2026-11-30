"""Collecte ciblée des compositions et absences (MatchIQ 3.2).

Deux appels API-Football par rencontre : compositions et blessures/suspensions.
Le script n'écrit jamais de composition inventée. Sans --apply, il affiche
seulement ce que le fournisseur retourne.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone

from backend.app.api_football_provider import fetch_fixture_injuries, fetch_fixture_lineups
from backend.app.v3.recovery import store_availability_events, store_fixture_lineups


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--match-id", action="append", required=True)
    parser.add_argument("--fixture-id", default="1557480")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    report = []
    for match_id in args.match_id:
        match = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
        if match is None:
            report.append({"match_id": match_id, "error": "match introuvable"})
            continue
        match = dict(match)
        lineups, lineup_meta = fetch_fixture_lineups(args.fixture_id)
        injuries, injury_meta = fetch_fixture_injuries(args.fixture_id)
        entry = {
            "match_id": match_id,
            "fixture_id": args.fixture_id,
            "lineup_teams": len(lineups),
            "injuries": len(injuries),
            "lineup_meta": lineup_meta,
            "injury_meta": injury_meta,
            "stored": None,
        }
        if args.apply:
            entry["stored"] = {
                "lineups": store_fixture_lineups(conn, match_id, lineups) if lineups else {},
                "availability": store_availability_events(conn, match, injuries),
                "observed_at": datetime.now(timezone.utc).isoformat(),
            }
        report.append(entry)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
