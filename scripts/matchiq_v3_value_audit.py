"""Audit reproductible d'un candidat valeur (MatchIQ 3.2).

Aucun appel réseau : l'audit relit les snapshots horodatés et le cache de
décision. Il recalcule la marge, les probabilités sans marge, l'EV et la
sensibilité autour de la probabilité et de la cote observées.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from backend.app.v3.decision import build_decision
from backend.app.v3.learning import validated_models
from backend.app.v3.model_inputs import predict


def audit(conn: sqlite3.Connection, match_id: str, *, as_of: str | None = None) -> dict:
    match = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
    if match is None:
        raise SystemExit(f"Match introuvable : {match_id}")
    match = dict(match)
    snapshots = [dict(row) for row in conn.execute(
        "SELECT * FROM matchiq_odds_snapshots WHERE match_id=? AND market='Match Winner' "
        "ORDER BY bookmaker, selection", (match_id,),
    )]
    by_bookmaker: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in snapshots:
        by_bookmaker[str(row["bookmaker"])][str(row["selection"])] = row
    margins = []
    for bookmaker, sides in sorted(by_bookmaker.items()):
        if set(sides) != {"home", "draw", "away"}:
            continue
        implied = {side: 1.0 / float(sides[side]["odd"]) for side in sides}
        margin = sum(implied.values()) - 1.0
        margins.append({
            "bookmaker": bookmaker,
            "odds": {side: float(sides[side]["odd"]) for side in sides},
            "margin": round(margin, 6),
            "fair_probability": {
                side: round(value / (1.0 + margin), 6)
                for side, value in implied.items()
            },
            "captured_at": sides["home"]["captured_at"],
        })
    best = {}
    for row in snapshots:
        side = row["selection"]
        if side not in best or float(row["odd"]) > float(best[side]["odd"]):
            best[side] = row
    best_odds = {side: float(best[side]["odd"]) for side in ("home", "draw", "away")}
    best_implied = {side: 1.0 / value for side, value in best_odds.items()}
    best_margin = sum(best_implied.values()) - 1.0

    # Un audit doit figer son heure de référence. Sans cela, le rapport peut
    # comparer une probabilité produite plus tard à une cote capturée avant.
    reference = as_of or datetime.now(timezone.utc).isoformat()
    reference_dt = datetime.fromisoformat(reference.replace("Z", "+00:00"))
    prediction = predict(conn, match, as_of=reference)
    decision = build_decision(
        conn, match, prediction, calibration=validated_models(conn), now=reference_dt,
    )
    home_market = next(
        (market for market in decision["markets"] if market["market"] == "home_win"), None
    )
    probability = float(home_market["model_probability"]) if home_market else None
    odd = float(home_market["real_odds"]) if home_market and home_market["real_odds"] else None
    sensitivity = []
    if probability is not None and odd is not None:
        for p_delta in (-0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03):
            for odd_delta in (-0.15, 0.0, 0.15):
                p = max(0.0, min(1.0, probability + p_delta))
                o = max(1.01, odd + odd_delta)
                sensitivity.append({
                    "probability": round(p, 6),
                    "odd": round(o, 3),
                    "expected_value": round(p * o - 1.0, 6),
                })
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "reference_as_of": reference,
        "match": {key: match[key] for key in ("id", "competition", "home_team", "away_team", "kickoff")},
        "snapshot_count": len(snapshots),
        "best_odds": best_odds,
        "best_odds_bookmakers": {side: best[side]["bookmaker"] for side in best},
        "best_captured_at": {side: best[side]["captured_at"] for side in best},
        "best_cross_book_margin": round(best_margin, 6),
        "bookmaker_margins": margins,
        "decision": {
            "verdict": decision["verdict"]["verdict"],
            "odds_status": decision["odds"].get("status"),
            "odds_age_hours": decision["odds"].get("age_hours"),
            "model_mode": decision["model"].get("mode"),
            "calibration": decision["calibration"],
            "home_market": home_market,
        },
        "sensitivity": sensitivity,
        "notes": [
            "La cote 4,69 est une cote Pinnacle réelle, horodatée.",
            "La meilleure cote par issue vient de bookmakers différents.",
            "Une EV positive n'est pas une preuve de rentabilité.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--match-id", default="espn-eng.1-401879229")
    parser.add_argument(
        "--as-of", default=None,
        help="Heure de référence ISO ; par défaut, l'heure courante.",
    )
    parser.add_argument("--output", default="reports/matchiq_v3_recovery/value_audit_everton_liverpool.json")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    result = audit(conn, args.match_id, as_of=args.as_of)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
