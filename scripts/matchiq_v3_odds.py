"""Collecte des cotes futures MatchIQ 3.1 (API-Football, pré-match)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone

from backend.app.api_football_odds_provider import fetch_odds_snapshots
from backend.app.api_football_provider import fetch_api_football_fixtures, _today_attempt_count
from backend.app.match_identity import same_fixture
from backend.app.v3.recovery import fixture_identity

TARGETS = ("Premier League", "Serie A", "La Liga", "Bundesliga", "Ligue 1")


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS matchiq_odds_snapshots ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, fixture_id TEXT NOT NULL, "
        "match_id TEXT NOT NULL, bookmaker TEXT, market TEXT NOT NULL, line TEXT, "
        "selection TEXT NOT NULL, odd REAL NOT NULL, published_at TEXT, "
        "captured_at TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'pre_match', "
        "source TEXT NOT NULL DEFAULT 'api_football', raw_json TEXT, "
        "UNIQUE(fixture_id, bookmaker, market, line, selection, captured_at))"
    )
    conn.commit()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--max", type=int, default=5)
    parser.add_argument("--days-ahead", type=int, default=2)
    parser.add_argument("--skip-covered", action="store_true",
                        help="Ne pas refetcher une rencontre qui possède déjà des snapshots.")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    ensure_table(conn)
    now = datetime.now(timezone.utc)
    print("attempts_before", _today_attempt_count())

    payload = fetch_api_football_fixtures(days_ahead=args.days_ahead)
    items = payload.get("items") or []
    print("fixtures_api", len(items), "requests", payload.get("network_requests_made"),
          "failures", payload.get("failures"))

    candidates = []
    for row in items:
        kickoff = row.get("kickoff")
        if not kickoff or kickoff <= now.isoformat():
            continue
        competition = str(row.get("competition") or "")
        if not any(target in competition for target in TARGETS):
            continue
        candidates.append(row)

    db_rows = [dict(row) for row in conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff FROM matches "
        "WHERE kickoff > ?", (now.isoformat(),)
    )]
    index = {}
    for row in db_rows:
        key = fixture_identity(row)
        if key is not None:
            index.setdefault(key, []).append(row)

    selected = []
    covered = {
        str(row[0]) for row in conn.execute("SELECT DISTINCT match_id FROM matchiq_odds_snapshots")
    } if args.skip_covered else set()
    seen = set()
    for row in candidates:
        key = fixture_identity(row)
        matches = index.get(key, []) if key else []
        if len(matches) == 1 and matches[0]["id"] not in covered:
            selected.append((row, matches[0]))
            seen.add(matches[0]["id"])
        if len(selected) >= args.max:
            break
    # Si toutes les rencontres disponibles sont déjà couvertes, on rafraîchit
    # les plus anciennes plutôt que de ne rien faire (fraîcheur des cotes).
    if args.skip_covered and len(selected) < args.max:
        for row in candidates:
            key = fixture_identity(row)
            matches = index.get(key, []) if key else []
            if len(matches) == 1 and matches[0]["id"] in covered and matches[0]["id"] not in seen:
                selected.append((row, matches[0]))
                seen.add(matches[0]["id"])
            if len(selected) >= args.max:
                break
    print("matched_candidates", len(selected))
    for row, match in selected:
        print("candidate", row["id"], row["competition"], row["home_team"],
              row["away_team"], row["kickoff"], "->", match["id"])

    summary = {"fixtures": 0, "snapshots": 0, "with_odds": 0, "errors": [], "matches": []}
    for row, match in selected:
        fixture_id = str(row["id"]).split(":")[-1]
        try:
            fetched = fetch_odds_snapshots(fixture_id, row["home_team"], row["away_team"])
        except Exception as exc:
            summary["errors"].append({"fixture_id": fixture_id, "error": str(exc)[:300]})
            continue
        snapshots = fetched["snapshots"]
        summary["fixtures"] += 1
        summary["snapshots"] += len(snapshots)
        if snapshots:
            summary["with_odds"] += 1
        best = {}
        for item in snapshots:
            side = item["selection"]
            if side not in best or item["odd"] > best[side]["odd"]:
                best[side] = {"odd": item["odd"], "bookmaker": item["bookmaker"],
                              "market": item["market"]}
        captured = fetched["captured_at"]
        for item in snapshots:
            conn.execute(
                "INSERT INTO matchiq_odds_snapshots"
                "(fixture_id, match_id, bookmaker, market, line, selection, odd, "
                "published_at, captured_at, kind, source, raw_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (fixture_id, match["id"], item["bookmaker"], item["market"],
                 item["line"], item["selection"], item["odd"], item["published_at"],
                 captured, item["kind"], item["source"], item["raw_json"]),
            )
        conn.execute(
            "INSERT INTO matchiq_odds_cache"
            "(fixture_id, match_id, odds_json, captured_at, raw_events, status) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(fixture_id) DO UPDATE SET "
            "match_id=excluded.match_id, odds_json=excluded.odds_json, "
            "captured_at=excluded.captured_at, raw_events=excluded.raw_events, "
            "status=excluded.status",
            (fixture_id, match["id"], json.dumps(best, ensure_ascii=False), captured,
             int(fetched.get("raw_events") or 0), "ok" if best else "no_odds"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO matchiq_match_sources"
            "(entity_type, match_id, source, source_label, external_id, source_scope, "
            "identifier_kind, registered_at, last_seen_at, record_updated_at) "
            "VALUES ('fixture',?,?,?,?,?,?,?,?,?)",
            (match["id"], "api_football", "api-football", fixture_id, None,
             "provider_id", captured, captured, captured),
        )
        summary["matches"].append({
            "fixture_id": fixture_id, "match_id": match["id"],
            "snapshots": len(snapshots), "best": best,
        })
    conn.commit()
    summary["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
    summary["attempts_after"] = _today_attempt_count()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
