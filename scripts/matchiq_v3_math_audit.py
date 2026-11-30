"""Audit mathématique reproductible de la décision Everton–Liverpool."""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from backend.app.v2.unified_context import build_context
from backend.app.v3.decision import build_decision
from backend.app.v3.learning import validated_models
from backend.app.v3.model_inputs import predict


def _check(name: str, condition: bool, detail: float | None = None) -> dict:
    return {"check": name, "ok": bool(condition), "detail": detail}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--match-id", default="espn-eng.1-401879229")
    parser.add_argument("--as-of", default="2026-11-29T07:45:00+00:00")
    parser.add_argument("--output", default="reports/matchiq_v3_recovery/math_audit_everton.json")
    args = parser.parse_args()
    reference = datetime.fromisoformat(args.as_of)
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    match = dict(conn.execute("SELECT * FROM matches WHERE id=?", (args.match_id,)).fetchone())
    prediction = predict(conn, match, as_of=args.as_of)
    decision = build_decision(conn, match, prediction, calibration=validated_models(conn), now=reference)

    snapshots = [dict(row) for row in conn.execute(
        "SELECT bookmaker, selection, odd, captured_at FROM matchiq_odds_snapshots "
        "WHERE match_id=? AND market='Match Winner' ORDER BY bookmaker, selection",
        (args.match_id,),
    )]
    by_book: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in snapshots:
        by_book[str(row["bookmaker"])][str(row["selection"])] = row
    books = []
    for bookmaker, sides in sorted(by_book.items()):
        if set(sides) != {"home", "draw", "away"}:
            continue
        raw = {side: 1.0 / float(sides[side]["odd"]) for side in sides}
        overround = sum(raw.values())
        margin = overround - 1.0
        fair = {side: raw[side] / overround for side in raw}
        books.append({
            "bookmaker": bookmaker,
            "odds": {side: float(sides[side]["odd"]) for side in sides},
            "raw_probability": {side: round(raw[side], 6) for side in raw},
            "fair_probability": {side: round(fair[side], 6) for side in fair},
            "overround": round(overround, 6),
            "margin": round(margin, 6),
            "captured_at": sides["home"]["captured_at"],
        })

    home = next(item for item in decision["markets"] if item["market"] == "home_win")
    expected = {
        "implied_probability_gross": 1.0 / home["real_odds"],
        "edge_gross_percent": (home["model_probability"] - 1.0 / home["real_odds"]) * 100,
        "edge_fair_percent": (home["model_probability"] - home["market_probability"]) * 100,
        "expected_value_per_unit": home["model_probability"] * home["real_odds"] - 1.0,
    }
    checks = [
        _check("gross_probability", abs(home["implied_probability_gross"] - expected["implied_probability_gross"]) < 5e-6),
        _check("edge_gross", abs(home["edge_gross_percent"] - expected["edge_gross_percent"]) < 5e-3),
        _check("edge_fair", abs(home["edge_fair_percent"] - expected["edge_fair_percent"]) < 5e-3),
        _check("expected_value", abs(home["expected_value_per_unit"] - expected["expected_value_per_unit"]) < 5e-6),
        _check("kelly_cap", home["kelly_fraction"] <= 0.05 + 1e-9),
    ]
    for item in books:
        checks.append(_check(
            f"book_{item['bookmaker']}_sum_fair",
            abs(sum(item["fair_probability"].values()) - 1.0) < 1e-5,
            sum(item["fair_probability"].values()),
        ))

    current = build_context(conn, match, as_of=args.as_of, persist=True)
    without = build_context(conn, match, as_of=args.as_of, persist=False, ignore_availability=True)
    current_probs = current.probabilities()["probabilities"]
    without_probs = without.probabilities()["probabilities"]
    impact = {
        side: round(current_probs[side] - without_probs[side], 6)
        for side in ("home_win", "draw", "away_win")
    }

    report = {
        "match": {key: match[key] for key in ("id", "competition", "home_team", "away_team", "kickoff")},
        "as_of": args.as_of,
        "snapshots": len(snapshots),
        "books": books,
        "decision_home_win": home,
        "expected_home_win": {key: round(value, 6) for key, value in expected.items()},
        "checks": checks,
        "checks_ok": all(item["ok"] for item in checks),
        "availability": current.availability,
        "context": {
            "mode": current.mode,
            "version": current.context_version,
            "inputs_hash": current.inputs_hash,
            "as_of": current.as_of,
        },
        "availability_impact": {
            "method": "même contexte, absences neutralisées (audit uniquement)",
            "current_probabilities": {key: round(value, 6) for key, value in current_probs.items()},
            "without_availability_probabilities": {key: round(value, 6) for key, value in without_probs.items()},
            "delta": impact,
            "expected_goals_current": current.as_dict()["expected_goals"],
            "expected_goals_without": without.as_dict()["expected_goals"],
            "note": "Impact descriptif sur une rencontre, pas une preuve de gain statistique.",
        },
        "notes": [
            "Chaque cote est associée à la marge du bookmaker qui l'a publiée.",
            "La meilleure cote par issue peut provenir de books différents ; la marge globale n'est alors pas un chiffre unique.",
            "Une EV positive n'est pas une preuve de rentabilité.",
        ],
    }
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("checks_ok", "checks", "decision_home_win", "availability_impact")}, ensure_ascii=False, indent=2))
    return 0 if report["checks_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
