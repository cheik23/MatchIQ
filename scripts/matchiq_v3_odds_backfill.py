"""Étend les snapshots de cotes depuis les payloads déjà stockés (sans réseau).

Les 135 snapshots 3.1 ne conservaient que 1N2. L'événement API-Football brut
contenait aussi la double chance, les totaux 1,5/2,5 et le BTTS. Ce script
réextrait ces marchés avec le même horodatage, sans appeler le fournisseur.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone

from backend.app.api_football_odds_provider import extract_odds_snapshots
from scripts.matchiq_v3_odds import ensure_table

TARGET_MARKETS = {"double_chance", "over_under", "btts"}


def backfill(conn: sqlite3.Connection) -> dict:
    ensure_table(conn)
    rows = conn.execute(
        "SELECT fixture_id, match_id, captured_at, raw_json "
        "FROM matchiq_odds_snapshots WHERE raw_json IS NOT NULL "
        "AND fixture_id IS NOT NULL AND captured_at IS NOT NULL"
    ).fetchall()
    teams_by_match = {
        str(row[0]): (str(row[1] or ""), str(row[2] or ""))
        for row in conn.execute("SELECT id, home_team, away_team FROM matches")
    }
    events: dict[tuple[str, str], tuple[str, str, dict]] = {}
    for fixture_id, match_id, captured_at, raw_json in rows:
        try:
            event = json.loads(raw_json)
        except (TypeError, ValueError):
            continue
        key = (str(fixture_id), str(captured_at))
        events.setdefault(key, (str(match_id), str(raw_json), event))

    counts = Counter()
    for (fixture_id, captured_at), (match_id, raw_json, event) in events.items():
        teams = event.get("teams") or {}
        home = (teams.get("home") or {}).get("name") or ""
        away = (teams.get("away") or {}).get("name") or ""
        if not home or not away:
            home, away = teams_by_match.get(match_id, ("", ""))
        if not home or not away:
            continue
        snapshots = extract_odds_snapshots(
            {"response": [event]}, fixture_id=fixture_id,
            home_team=home, away_team=away, captured_at=captured_at,
        )
        for item in snapshots:
            if item["market"] not in TARGET_MARKETS:
                continue
            cursor = conn.execute(
                "INSERT INTO matchiq_odds_snapshots"
                "(fixture_id, match_id, bookmaker, market, line, selection, odd, "
                "published_at, captured_at, kind, source, raw_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (fixture_id, match_id, item["bookmaker"], item["market"],
                 item["line"], item["selection"], item["odd"],
                 item.get("published_at"), captured_at, "pre_match",
                 "api_football_backfill", raw_json),
            )
            if cursor.rowcount:
                counts[item["market"]] += 1
    conn.commit()
    return {"events": len(events), "inserted": dict(counts),
            "total": sum(counts.values())}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    result = backfill(conn)
    print(json.dumps({
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
