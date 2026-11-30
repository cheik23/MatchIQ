"""Performance mesurée des modèles, sans extrapolation.

Les métriques sont calculées uniquement sur des prédictions dont l'issue est
réglée. Un groupe trop petit est signalé, jamais classé comme « meilleur ».
"""
from __future__ import annotations

import math
import sqlite3
from collections import defaultdict
from typing import Any

MIN_REPORTABLE = 30


def summarize(
    conn: sqlite3.Connection,
    *,
    is_backtest: int | None = 1,
    market: str | None = None,
) -> dict[str, Any]:
    clause = "" if is_backtest is None else " AND p.is_backtest=?"
    params: list[Any] = []
    if is_backtest is not None:
        params.append(int(is_backtest))
    if market:
        clause += " AND p.market=?"
        params.append(market)
    rows = conn.execute(
        "SELECT p.model_name, p.model_version, p.market, "
        "COALESCE(p.probability_calibrated, p.probability_raw) AS probability, "
        "o.settled FROM predictions p JOIN prediction_outcomes o "
        "ON o.prediction_id=p.prediction_id "
        "WHERE o.settled IS NOT NULL" + clause,
        params,
    ).fetchall()
    groups: dict[tuple[str, str, str], list[dict[str, float]]] = defaultdict(list)
    for row in rows:
        groups[(str(row[0]), str(row[1]), str(row[2]))].append({
            "p": float(row[3]), "y": int(row[4]),
        })
    items = []
    for (model_name, version, group_market), samples in groups.items():
        brier = sum((item["p"] - item["y"]) ** 2 for item in samples) / len(samples)
        logloss = -sum(
            math.log(max(item["p"] if item["y"] else 1.0 - item["p"], 1e-12))
            for item in samples
        ) / len(samples)
        accuracy = sum(1 for item in samples if (item["p"] >= 0.5) == bool(item["y"])) / len(samples)
        items.append({
            "model_name": model_name,
            "model_version": version,
            "market": group_market,
            "n": len(samples),
            "brier": round(brier, 6),
            "log_loss": round(logloss, 6),
            "accuracy": round(accuracy, 6),
            "reportable": len(samples) >= MIN_REPORTABLE,
        })
    items.sort(key=lambda item: (item["brier"], -item["n"]))
    return {
        "source": "predictions + prediction_outcomes",
        "is_backtest": is_backtest,
        "market": market,
        "groups": items,
        "count": len(items),
        "minimum_reportable": MIN_REPORTABLE,
        "warning": (
            "Un groupe de moins de 30 observations est affiché mais ne doit pas "
            "être utilisé pour déclarer un modèle supérieur."
        ),
    }