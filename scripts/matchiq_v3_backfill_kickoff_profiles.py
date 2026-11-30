"""Complète uniquement les profils KickoffAPI déjà observés, sans inventer.

Les 40 lignes Preston/Stoke étaient liées à la bonne rencontre mais leurs
profils joueurs n'avaient pas encore d'équipe canonique. Les noms d'équipe et
les postes viennent du `raw_json` du fournisseur, et l'équipe est résolue par
le registre existant.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from backend.app.v2.team_registry import TeamRegistry

POSITION_GROUPS = {"G": "goalkeeper", "D": "defender", "M": "midfielder", "F": "attacker"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--fixture-external-id", default="fx_kF5gD8LULz8d")
    parser.add_argument("--output", default="reports/matchiq_v3_recovery/kickoff_profiles_3.3.json")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    registry = TeamRegistry.from_db(conn)
    rows = [dict(row) for row in conn.execute(
        "SELECT s.player_key, s.team_name, s.raw_json, s.captured_at, "
        "p.canonical_team_id, p.display_name, p.position, p.position_group "
        "FROM player_match_stats s JOIN players p ON p.player_key=s.player_key "
        "WHERE s.fixture_external_id=? ORDER BY s.player_key",
        (args.fixture_external_id,),
    )]
    updated = []
    unchanged = 0
    rejected = []
    now = datetime.now(timezone.utc).isoformat()
    for row in rows:
        raw = json.loads(row["raw_json"] or "{}")
        team_name = str((raw.get("team") or {}).get("name") or row["team_name"] or "")
        resolved = registry.resolve(team_name, "england championship")
        if not resolved.team_id:
            rejected.append({"player_key": row["player_key"], "reason": "team_unresolved", "team": team_name})
            continue
        games = ((raw.get("statistics") or [{}])[0].get("games") or {})
        provider_position = str(games.get("position") or "").upper()[:1]
        position_group = POSITION_GROUPS.get(provider_position)
        if row["canonical_team_id"] == resolved.team_id and row["position_group"] == position_group:
            unchanged += 1
            continue
        conn.execute(
            "UPDATE players SET canonical_team_id=?, position=COALESCE(?, position), "
            "position_group=COALESCE(?, position_group), updated_at=?, last_seen_at=? "
            "WHERE player_key=?",
            (resolved.team_id, provider_position or None, position_group,
             now, row["captured_at"] or now, row["player_key"]),
        )
        exists = conn.execute(
            "SELECT 1 FROM player_team_memberships WHERE source='kickoffapi' AND player_key=? "
            "AND team_name=? LIMIT 1", (row["player_key"], team_name),
        ).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO player_team_memberships"
                "(source, source_label, team_external_id, team_name, player_key, position, "
                "observed_at, raw_json, membership_status, is_current_confirmed) "
                "VALUES ('kickoffapi','KickoffAPI',?,?,?,?,?,?, 'confirmed', 1)",
                (str((raw.get("team") or {}).get("id") or ""), team_name, row["player_key"],
                 provider_position or None, row["captured_at"] or now,
                 json.dumps(raw.get("team") or {}, ensure_ascii=False)),
            )
        history = conn.execute(
            "SELECT 1 FROM player_team_history WHERE player_key=? AND team_id=? LIMIT 1",
            (row["player_key"], resolved.team_id),
        ).fetchone()
        if not history:
            conn.execute(
                "INSERT INTO player_team_history"
                "(player_key, team_id, from_date, to_date, source, confidence, observed_at) "
                "VALUES (?,?,?,?, 'kickoffapi', 'confirmed', ?)",
                (row["player_key"], resolved.team_id, str(row["captured_at"] or now)[:10],
                 None, row["captured_at"] or now),
            )
        updated.append({
            "player_key": row["player_key"],
            "name": row["display_name"],
            "team_id": resolved.team_id,
            "team": team_name,
            "position_group": position_group,
            "previous_team_id": row["canonical_team_id"],
        })
    conn.commit()
    report = {
        "fixture_external_id": args.fixture_external_id,
        "rows": len(rows),
        "updated": len(updated),
        "unchanged": unchanged,
        "rejected": rejected,
        "players": updated,
        "source": "kickoffapi raw_json (team + position), registre local",
        "created_at": now,
    }
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("rows", "updated", "unchanged", "rejected")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
