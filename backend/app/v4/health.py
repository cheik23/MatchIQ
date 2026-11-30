"""État de santé des données et alertes de fraîcheur.

Le rapport distingue une donnée absente d'une donnée périmée : les deux ne
doivent jamais être présentées comme une analyse fiable.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

STALE_ODDS_HOURS = 6


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _count(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> int:
    try:
        row = conn.execute(sql, params).fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    except sqlite3.Error:
        return 0


def _parse(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def audit(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    conflicts = {
        str(row[0]): int(row[1])
        for row in conn.execute(
            "SELECT field_name, COUNT(*) FROM matchiq_match_conflicts "
            "WHERE status='open' GROUP BY field_name"
        )
    } if _has_table(conn, "matchiq_match_conflicts") else {}
    resolutions = {
        str(row[0]): int(row[1])
        for row in conn.execute(
            "SELECT category, COUNT(*) FROM matchiq_fixture_resolution GROUP BY category"
        )
    } if _has_table(conn, "matchiq_fixture_resolution") else {}

    stale_matches = 0
    odds_matches = 0
    if _has_table(conn, "matchiq_odds_snapshots"):
        odds_matches = _count(
            conn, "SELECT COUNT(DISTINCT match_id) FROM matchiq_odds_snapshots"
        )
        rows = conn.execute(
            "SELECT match_id, MAX(captured_at) AS latest FROM matchiq_odds_snapshots "
            "GROUP BY match_id"
        ).fetchall()
        for row in rows:
            captured = _parse(row[1])
            if captured is None or (now - captured).total_seconds() > STALE_ODDS_HOURS * 3600:
                stale_matches += 1

    coverage: list[dict[str, Any]] = []
    if _has_table(conn, "player_match_stats"):
        for row in conn.execute(
            "SELECT competition_name, COUNT(*) AS rows, COUNT(DISTINCT player_key) AS players "
            "FROM player_match_stats GROUP BY competition_name ORDER BY rows DESC"
        ):
            coverage.append({
                "competition": row[0], "stat_rows": int(row[1]), "players": int(row[2]),
            })

    source_status = []
    if _has_table(conn, "matchiq_source_sync_status"):
        try:
            source_status = [dict(row) for row in conn.execute(
                "SELECT * FROM matchiq_source_sync_status ORDER BY source"
            )]
        except sqlite3.Error:
            source_status = []

    past_missing = _count(
        conn,
        "SELECT COUNT(*) FROM matches WHERE home_score IS NULL AND kickoff < ?",
        (now_iso,),
    )
    future = _count(
        conn,
        "SELECT COUNT(*) FROM matches WHERE kickoff > ?",
        (now_iso,),
    )
    # Une rencontre future ne peut pas avoir de score. Ces lignes existent
    # réellement (12 au 29/11/2026) : elles sont signalées, jamais corrigées
    # en silence, car le score peut venir d'un autre objet ou d'un fuseau mal lu.
    future_scored = _count(
        conn,
        "SELECT COUNT(*) FROM matches WHERE kickoff > ? AND home_score IS NOT NULL",
        (now_iso,),
    )
    future_scored_sample = [
        {
            "id": row[0], "kickoff": row[1],
            "score": f"{row[2]}-{row[3]}", "source": row[4],
        }
        for row in conn.execute(
            "SELECT id, kickoff, home_score, away_score, data_source FROM matches "
            "WHERE kickoff > ? AND home_score IS NOT NULL ORDER BY kickoff LIMIT 5",
            (now_iso,),
        )
    ]
    snapshots = _count(conn, "SELECT COUNT(*) FROM matchiq_odds_snapshots")
    manual = _count(conn, "SELECT COUNT(*) FROM matchiq_manual_odds")
    lineups = _count(conn, "SELECT COUNT(*) FROM lineups")
    availability = _count(conn, "SELECT COUNT(*) FROM availability_events")
    official_standings = _count(conn, "SELECT COUNT(*) FROM matchiq_official_standings")
    settled = _count(conn, "SELECT COUNT(*) FROM prediction_outcomes")
    settled_live = _count(
        conn,
        "SELECT COUNT(*) FROM prediction_outcomes o JOIN predictions p "
        "ON p.prediction_id=o.prediction_id WHERE p.is_backtest=0",
    )
    players_team = _count(
        conn,
        "SELECT COUNT(*) FROM players WHERE canonical_team_id IS NOT NULL AND canonical_team_id <> ''",
    )

    alerts: list[dict[str, str]] = []
    if conflicts.get("home_score") or conflicts.get("away_score"):
        alerts.append({
            "severity": "critical",
            "code": "score_conflicts_open",
            "message": "Des scores contradictoires restent non résolus : ils ne doivent pas servir à calibrer.",
        })
    if stale_matches:
        alerts.append({
            "severity": "warning",
            "code": "stale_odds",
            "message": f"{stale_matches} rencontre(s) n'ont aucune cote de moins de {STALE_ODDS_HOURS} h.",
        })
    if past_missing:
        alerts.append({
            "severity": "warning",
            "code": "missing_past_results",
            "message": f"{past_missing} rencontre(s) passée(s) n'ont pas de score dans matches.",
        })
    if future_scored:
        alerts.append({
            "severity": "critical",
            "code": "future_matches_with_score",
            "message": (
                f"{future_scored} rencontre(s) future(s) portent déjà un score : "
                "incohérence temporelle, ces scores ne doivent pas être utilisés "
                "comme résultats ni comme variables d'entrée."
            ),
        })
    if lineups == 0:
        alerts.append({
            "severity": "warning",
            "code": "no_confirmed_lineups",
            "message": "Aucune composition officielle : la fusion ne peut pas être confirmée.",
        })
    if manual == 0:
        alerts.append({
            "severity": "info",
            "code": "no_manual_odds",
            "message": "Aucune cote manuelle Winamax n'est enregistrée.",
        })
    if settled_live == 0:
        alerts.append({
            "severity": "warning",
            "code": "no_settled_live_predictions",
            "message": "Aucune prédiction live réglée : la calibration live n'est pas mesurable.",
        })
    if coverage and not any(
        item["competition"] not in {"Premier League", "League Two", "Championship"}
        for item in coverage
    ):
        alerts.append({
            "severity": "warning",
            "code": "player_coverage_narrow",
            "message": "Les statistiques joueurs sont concentrées sur l'Angleterre.",
        })

    status = "critical" if any(a["severity"] == "critical" for a in alerts) else (
        "degraded" if alerts else "ok"
    )
    return {
        "status": status,
        "generated_at": now_iso,
        "counts": {
            "historical_matches": _count(conn, "SELECT COUNT(*) FROM historical_matches"),
            "matches": _count(conn, "SELECT COUNT(*) FROM matches"),
            "matches_past_without_score": past_missing,
            "matches_future": future,
            "matches_future_with_score": future_scored,
            "matches_future_with_score_sample": future_scored_sample,
            "odds_snapshots": snapshots,
            "odds_matches": odds_matches,
            "stale_odds_matches": stale_matches,
            "manual_odds": manual,
            "availability_events": availability,
            "official_standings": official_standings,
            "lineups": lineups,
            "players_with_team": players_team,
            "settled_predictions": settled,
            "settled_live_predictions": settled_live,
            "settled_backtest_predictions": settled - settled_live,
        },
        "open_conflicts": conflicts,
        "resolution_categories": resolutions,
        "player_coverage": coverage,
        "source_sync": source_status,
        "alerts": alerts,
        "rules": {
            "stale_odds_hours": STALE_ODDS_HOURS,
            "score_conflicts_block_calibration": True,
            "missing_data_is_not_zero": True,
        },
    }