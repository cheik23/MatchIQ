"""Audit des cotes : couverture, séries, marge, clôtures, CLV (lecture seule).

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_odds_audit
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from backend.app.v3.decision import devig_1x2
from backend.app.v4 import odds_movement


def _devig_audit(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        "SELECT match_id, bookmaker, selection, odd, captured_at, market FROM matchiq_odds_snapshots "
        "WHERE odd > 1.0 ORDER BY match_id, bookmaker, captured_at"
    ).fetchall()
    series: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)
    for row in rows:
        if odds_movement.market_key(row["market"]) != "1x2":
            continue
        series[(row["match_id"], row["bookmaker"])].setdefault(
            row["captured_at"], {}
        )[row["selection"]] = float(row["odd"])
    results = []
    for (match_id, bookmaker), captures in series.items():
        complete = {
            captured: prices for captured, prices in captures.items()
            if {"home", "draw", "away"} <= set(prices)
        }
        if not complete:
            continue
        captured = max(complete)
        prices = complete[captured]
        report = devig_1x2(prices)
        if not report:
            continue
        results.append({
            "match_id": match_id,
            "bookmaker": bookmaker,
            "captured_at": captured,
            "odds": prices,
            "overround": round(report["overround"], 6),
            "margin_percent": round((report["overround"] - 1) * 100, 4),
            "fair_probabilities": {k: round(v, 6) for k, v in report["fair"].items()},
            "sum_fair": round(sum(report["fair"].values()), 9),
            "simultaneous": True,
        })
    margins = [item["margin_percent"] for item in results]
    return {
        "complete_1x2_series": len(results),
        "margin_min_percent": round(min(margins), 4) if margins else None,
        "margin_mean_percent": round(mean(margins), 4) if margins else None,
        "margin_max_percent": round(max(margins), 4) if margins else None,
        "examples": results[:5],
        "highest_margins": sorted(results, key=lambda item: -item["margin_percent"])[:3],
        "lowest_margins": sorted(results, key=lambda item: item["margin_percent"])[:3],
        "note": (
            "Une marge n'est calculée que sur les trois issues du même bookmaker "
            "capturées au même instant ; aucun mélange de bookmakers."
        ),
    }


def build(conn: sqlite3.Connection, now: datetime) -> dict:
    conn.row_factory = sqlite3.Row
    snapshots = conn.execute("SELECT COUNT(*) FROM matchiq_odds_snapshots").fetchone()[0]
    matches = conn.execute(
        "SELECT COUNT(DISTINCT match_id) FROM matchiq_odds_snapshots WHERE match_id IS NOT NULL"
    ).fetchone()[0]
    bookmakers = [row[0] for row in conn.execute(
        "SELECT DISTINCT bookmaker FROM matchiq_odds_snapshots ORDER BY 1"
    )]
    markets = {
        odds_movement.market_key(row[0]): row[1] for row in conn.execute(
            "SELECT market, COUNT(*) FROM matchiq_odds_snapshots GROUP BY 1 ORDER BY 2 DESC"
        )
    }
    duplicates = conn.execute(
        "SELECT COUNT(*) FROM ("
        " SELECT match_id, bookmaker, market, line, selection, captured_at, COUNT(*) n"
        " FROM matchiq_odds_snapshots GROUP BY 1,2,3,4,5,6 HAVING n > 1)"
    ).fetchone()[0]
    invalid = conn.execute(
        "SELECT COUNT(*) FROM matchiq_odds_snapshots WHERE odd IS NULL OR odd <= 1.0"
    ).fetchone()[0]
    after_kickoff = conn.execute(
        "SELECT COUNT(*) FROM matchiq_odds_snapshots s JOIN matches m ON m.id=s.match_id "
        "WHERE s.captured_at > m.kickoff"
    ).fetchone()[0]
    manual = conn.execute("SELECT COUNT(*) FROM matchiq_manual_odds").fetchone()[0]
    manual_valid = conn.execute(
        "SELECT COUNT(*) FROM matchiq_manual_odds WHERE decimal_odd > 1.0"
    ).fetchone()[0]

    per_match = []
    totals = {"confirmed": 0, "too_far_from_kickoff": 0, "no_pre_kickoff_snapshot": 0}
    for row in conn.execute(
        "SELECT DISTINCT match_id FROM matchiq_odds_snapshots WHERE match_id IS NOT NULL"
    ):
        report = odds_movement.movement_for_match(conn, row[0], now=now)
        counts = report.get("closing_quality_counts", {})
        for key in totals:
            totals[key] += counts.get(key, 0)
        per_match.append({
            "match_id": row[0],
            "competition": (report.get("match") or {}).get("competition"),
            "kickoff": (report.get("match") or {}).get("kickoff"),
            "series": len(report.get("movements", [])),
            "closing_confirmed": counts.get("confirmed", 0),
            "closing_too_far": counts.get("too_far_from_kickoff", 0),
            "closing_unavailable": counts.get("no_pre_kickoff_snapshot", 0),
            "directions": report.get("direction_counts"),
        })

    earliest = conn.execute("SELECT MIN(captured_at) FROM matchiq_odds_snapshots").fetchone()[0]
    latest = conn.execute("SELECT MAX(captured_at) FROM matchiq_odds_snapshots").fetchone()[0]
    return {
        "generated_at": now.isoformat(),
        "declared_in_previous_report": {
            "snapshots": 1390, "matches": 15, "bookmakers": 9,
        },
        "measured": {
            "snapshots": snapshots,
            "matches_with_odds": matches,
            "bookmakers": len(bookmakers),
            "bookmaker_names": bookmakers,
            "markets_normalised": markets,
            "captured_window": [earliest, latest],
            "manual_odds_rows": manual,
            "manual_odds_valid": manual_valid,
        },
        "quality": {
            "duplicate_observations": duplicates,
            "invalid_odds": invalid,
            "captured_after_kickoff": after_kickoff,
            "missing_source": conn.execute(
                "SELECT COUNT(*) FROM matchiq_odds_snapshots WHERE source IS NULL"
            ).fetchone()[0],
            "missing_captured_at": conn.execute(
                "SELECT COUNT(*) FROM matchiq_odds_snapshots WHERE captured_at IS NULL"
            ).fetchone()[0],
            "missing_published_at": conn.execute(
                "SELECT COUNT(*) FROM matchiq_odds_snapshots WHERE published_at IS NULL"
            ).fetchone()[0],
        },
        "closing": {
            "rule_minutes": odds_movement.CLOSING_MAX_AGE_MINUTES,
            "series_confirmed": totals["confirmed"],
            "series_too_far": totals["too_far_from_kickoff"],
            "series_unavailable": totals["no_pre_kickoff_snapshot"],
            "matches_with_confirmed_closing": sum(
                1 for item in per_match if item["closing_confirmed"] > 0
            ),
            "per_match": per_match,
        },
        "devig": _devig_audit(conn),
        "clv": {
            "taken_prices_recorded": manual_valid,
            "observations": 0 if manual_valid == 0 else None,
            "status": "non mesurable" if manual_valid == 0 else "à mesurer",
            "reason": (
                "La CLV compare une cote réellement prise à la clôture. Aucune cote "
                "prise n'étant enregistrée, il n'existe aucune observation de CLV."
            ),
        },
        "limitations": [
            "19 rencontres seulement portent des cotes : les mouvements ne sont pas généralisables.",
            "Les snapshots proviennent d'un seul type de collecte ; published_at est absent partout.",
            "Une série confirmée n'est pas une preuve de clôture du marché : c'est la dernière observation disponible dans la fenêtre de 90 minutes.",
            "Aucun ROI ni CLV ne peut être calculé sans cotes prises ni règlements de paris.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--output", default="reports/matchiq_v4/odds_audit.json")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    try:
        report = build(conn, datetime.now(timezone.utc))
    finally:
        conn.close()
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "output": args.output,
        "measured": report["measured"],
        "quality": report["quality"],
        "closing": {k: v for k, v in report["closing"].items() if k != "per_match"},
        "devig": {k: v for k, v in report["devig"].items() if k != "examples"},
        "clv": report["clv"],
    }, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
