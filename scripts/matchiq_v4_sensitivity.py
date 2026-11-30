"""Grille de sensibilité EV ancrée sur la probabilité auditée.

Usage :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_sensitivity
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from backend.app.v4.sensitivity import explain_legacy_discrepancy, sensitivity_grid


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--probability", type=float, default=0.266574)
    parser.add_argument("--legacy-probability", type=float, default=0.261043)
    parser.add_argument("--odd", type=float, default=4.69)
    parser.add_argument("--output", default="reports/matchiq_v4/sensitivity_everton.json")
    args = parser.parse_args()
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "match": "Everton–Liverpool",
        "source": "math_audit_everton.json / decision_home_win",
        "grid": sensitivity_grid(args.probability, args.odd),
        "legacy_discrepancy": explain_legacy_discrepancy(
            args.probability, args.legacy_probability, args.odd,
        ),
        "note": (
            "La ligne -3 points / cote 4,54 doit être lue depuis 26,6574 % "
            "(7,40 % d'EV), et non depuis 26,1043 % (4,89 %)."
        ),
    }
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())