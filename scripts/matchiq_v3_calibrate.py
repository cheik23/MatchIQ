"""Règle les prédictions de backtest puis calibre les marchés (MatchIQ 3.0).

Usage :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_calibrate --source backtest --settle
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.v2.journal import (  # noqa: E402
    JOURNAL_MARKETS,
    settle_all_finished,
    settle_backtest,
)
from backend.app.v3.learning import calibrate_market, validated_models  # noqa: E402
from backend.app.v3.db_utils import connect  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(ROOT / "backend" / "matchiq.sqlite3"))
    parser.add_argument("--source", choices=("live", "backtest", "all"), default="backtest")
    parser.add_argument("--settle", action="store_true", help="règle d'abord les prédictions")
    parser.add_argument("--market", default=None)
    args = parser.parse_args()

    flag = None if args.source == "all" else (0 if args.source == "live" else 1)
    markets = [args.market] if args.market else list(JOURNAL_MARKETS)
    summary = {"settled_live": None, "settled_backtest": None, "results": [],
               "validated": [], "rejected": [], "insufficient": []}

    with connect(args.db) as conn:
        if args.settle:
            summary["settled_live"] = settle_all_finished(conn)
            summary["settled_backtest"] = settle_backtest(conn)
        for market in markets:
            result = calibrate_market(conn, market, is_backtest=flag)
            summary["results"].append(result)
            status = str(result.get("status", ""))
            if status == "validated":
                summary["validated"].append(market)
            elif status == "rejected":
                summary["rejected"].append(market)
            elif status.startswith("insufficient"):
                summary["insufficient"].append(market)
        summary["models"] = validated_models(conn)

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
