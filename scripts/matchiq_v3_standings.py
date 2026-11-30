"""Classements officiels MatchIQ 3.1 (football-data.org)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from backend.app.football_data_org_provider import fetch_standings

CODES = {
    "PL": "Premier League",
    "SA": "Serie A",
    "PD": "La Liga",
    "BL1": "Bundesliga",
    "FL1": "Ligue 1",
}


def main() -> int:
    conn = sqlite3.connect("backend/matchiq.sqlite3")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS matchiq_official_standings ("
        "competition_code TEXT PRIMARY KEY, competition_name TEXT, season TEXT, "
        "payload_json TEXT NOT NULL, fetched_at TEXT NOT NULL)"
    )
    stamp = datetime.now(timezone.utc).isoformat()
    summary = {}
    for code, name in CODES.items():
        try:
            payload = fetch_standings(code)
            season = str((payload.get("season") or {}).get("startDate") or "")
            conn.execute(
                "INSERT INTO matchiq_official_standings"
                "(competition_code, competition_name, season, payload_json, fetched_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT(competition_code) DO UPDATE SET "
                "competition_name=excluded.competition_name, season=excluded.season, "
                "payload_json=excluded.payload_json, fetched_at=excluded.fetched_at",
                (code, name, season, json.dumps(payload, ensure_ascii=False), stamp),
            )
            tables = payload.get("standings") or []
            rows = next(
                (item.get("table") or [] for item in tables if item.get("type") == "TOTAL"),
                [],
            )
            summary[code] = {
                "status": "ok", "rows": len(rows),
                "leader": (rows[0].get("team") or {}).get("name") if rows else None,
                "leader_points": rows[0].get("points") if rows else None,
                "season": season,
            }
        except Exception as exc:
            summary[code] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}
    conn.commit()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps({"integrity": conn.execute("PRAGMA integrity_check").fetchone()[0]}))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
