"""Intervalles de confiance appariés sur le backtest existant (sans réentraînement)."""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
from pathlib import Path

MODELS = ("legacy", "collective", "fused")


def _metrics(rows: list[dict], model: str) -> dict:
    brier = logloss = correct = 0.0
    for row in rows:
        home = int(row["score"].split("-")[0])
        away = int(row["score"].split("-")[1])
        actual = 0 if home > away else (1 if home == away else 2)
        probs = [float(row[f"p_{side}_{model}"]) for side in ("home", "draw", "away")]
        total = sum(probs)
        probs = [value / total for value in probs]
        brier += sum((probability - (1.0 if index == actual else 0.0)) ** 2
                     for index, probability in enumerate(probs))
        logloss += -math.log(max(1e-15, probs[actual]))
        correct += int(max(range(3), key=lambda index: probs[index]) == actual)
    n = len(rows)
    return {"n": n, "brier": brier / n, "log_loss": logloss / n, "accuracy": correct / n}


def _bootstrap(rows: list[dict], left: str, right: str, draws: int = 2000) -> dict:
    rng = random.Random(20261129)
    deltas_brier = []
    deltas_logloss = []
    n = len(rows)
    for _ in range(draws):
        sample = [rows[rng.randrange(n)] for _ in range(n)]
        a = _metrics(sample, left)
        b = _metrics(sample, right)
        deltas_brier.append(a["brier"] - b["brier"])
        deltas_logloss.append(a["log_loss"] - b["log_loss"])
    deltas_brier.sort()
    deltas_logloss.sort()
    def interval(values):
        return [values[int(draws * 0.025)], values[int(draws * 0.975) - 1]]
    return {
        "comparison": f"{left} - {right}",
        "brier_difference": _metrics(rows, left)["brier"] - _metrics(rows, right)["brier"],
        "brier_ci95": interval(deltas_brier),
        "log_loss_difference": _metrics(rows, left)["log_loss"] - _metrics(rows, right)["log_loss"],
        "log_loss_ci95": interval(deltas_logloss),
        "brier_ci_excludes_zero": interval(deltas_brier)[0] > 0 or interval(deltas_brier)[1] < 0,
        "log_loss_ci_excludes_zero": interval(deltas_logloss)[0] > 0 or interval(deltas_logloss)[1] < 0,
    }


def _binary_metrics(rows: list[dict], model: str, index: int) -> dict:
    brier = logloss = correct = 0.0
    for row in rows:
        home = int(row["score"].split("-")[0])
        away = int(row["score"].split("-")[1])
        actual = 0 if home > away else (1 if home == away else 2)
        probs = [float(row[f"p_{side}_{model}"]) for side in ("home", "draw", "away")]
        total = sum(probs)
        probability = probs[index] / total
        outcome = int(actual == index)
        brier += (probability - outcome) ** 2
        logloss += -math.log(max(1e-15, probability if outcome else 1.0 - probability))
        correct += int((probability >= 0.5) == bool(outcome))
    n = len(rows)
    return {"n": n, "brier": brier / n, "log_loss": logloss / n, "accuracy": correct / n}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default="reports/matchiq_v3_recovery/backtest_2026-11-29/predictions.csv")
    parser.add_argument("--output", default="reports/matchiq_v3_recovery/backtest_2026-11-29/model_ci.json")
    parser.add_argument("--draws", type=int, default=2000)
    args = parser.parse_args()
    with open(args.csv, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    report = {
        "source": args.csv,
        "rows": len(rows),
        "metrics": {model: _metrics(rows, model) for model in MODELS},
        "by_market": {
            outcome: {model: _binary_metrics(rows, model, index) for model in MODELS}
            for index, outcome in enumerate(("home_win", "draw", "away_win"))
        },
        "paired_bootstrap": [
            _bootstrap(rows, "fused", "collective", args.draws),
            _bootstrap(rows, "fused", "legacy", args.draws),
            _bootstrap(rows, "collective", "legacy", args.draws),
        ],
        "method": "bootstrap apparié par rencontre, 2 000 tirages, graine 20261129",
        "caveat": "Les IC décrivent l'échantillon observé, pas une garantie de gain futur.",
    }
    target = Path(args.output)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
