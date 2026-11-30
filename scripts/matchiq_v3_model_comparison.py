"""Comparaison appariée collectif / fusionné avec intervalle de confiance.

Lit l'export du backtest v2 (mêmes rencontres, mêmes forces collectives) et
calcule la différence de Brier, de log-loss et d'accuracy par rencontre.
L'intervalle est un bootstrap apparié percentile (2 000 rééchantillonnages),
pas une comparaison de moyennes indépendantes.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
from pathlib import Path
from statistics import mean

BOOTSTRAP = 2000
SEED = 20261129


def _outcome(score: str) -> int:
    home, away = (int(part) for part in score.split("-"))
    return 0 if home > away else 1 if home == away else 2


def _metrics(row: dict[str, str], prefix: str) -> tuple[float, float, int]:
    probs = [float(row[f"p_home_{prefix}"]), float(row[f"p_draw_{prefix}"]), float(row[f"p_away_{prefix}"])]
    actual = _outcome(row["score"])
    vector = [0.0, 0.0, 0.0]
    vector[actual] = 1.0
    brier = sum((probs[i] - vector[i]) ** 2 for i in range(3))
    logloss = -math.log(max(1e-15, probs[actual]))
    correct = int(max(range(3), key=lambda i: probs[i]) == actual)
    return brier, logloss, correct


def _bootstrap(rows: list[dict[str, str]]) -> dict[str, float]:
    rng = random.Random(SEED)
    deltas = []
    for row in rows:
        fused = _metrics(row, "fused")
        collective = _metrics(row, "collective")
        deltas.append((fused[0] - collective[0], fused[1] - collective[1], fused[2] - collective[2]))
    n = len(rows)
    deltas_brier, deltas_logloss, deltas_accuracy = [], [], []
    for _ in range(BOOTSTRAP):
        brier_delta = logloss_delta = accuracy_delta = 0.0
        for _ in range(n):
            b, l, a = deltas[rng.randrange(n)]
            brier_delta += b
            logloss_delta += l
            accuracy_delta += a
        brier_delta /= n
        logloss_delta /= n
        accuracy_delta /= n
        deltas_brier.append(brier_delta)
        deltas_logloss.append(logloss_delta)
        deltas_accuracy.append(accuracy_delta)
    def interval(values: list[float]) -> list[float]:
        values = sorted(values)
        return [round(values[int(0.025 * len(values))], 6), round(values[int(0.975 * len(values)) - 1], 6)]
    return {
        "brier_delta": round(mean(value[0] for value in deltas), 6),
        "brier_delta_ci95": interval(deltas_brier),
        "logloss_delta": round(mean(value[1] for value in deltas), 6),
        "logloss_delta_ci95": interval(deltas_logloss),
        "accuracy_delta": round(mean(value[2] for value in deltas), 6),
        "accuracy_delta_ci95": interval(deltas_accuracy),
    }


def _group(rows: list[dict[str, str]], predicate) -> dict:
    selected = [row for row in rows if predicate(row)]
    if not selected:
        return {"n": 0}
    return {"n": len(selected), **_bootstrap(selected)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", default="reports/matchiq_v3_recovery/backtest_2026-11-29.json")
    parser.add_argument("--output", default="reports/matchiq_v3_recovery/model_comparison.json")
    args = parser.parse_args()
    report = Path(args.report)
    summary = json.loads((report / "summary.json").read_text(encoding="utf-8"))
    with (report / "predictions.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    result = {
        "source": str(report),
        "reference": summary.get("models_same_sample"),
        "fusion_effect": summary.get("fusion_effect"),
        "paired_comparison": {
            "definition": "fusionné moins collectif, même rencontre, bootstrap apparié",
            "bootstrap_samples": BOOTSTRAP,
            "seed": SEED,
            "all": _group(rows, lambda row: True),
            "individual_collective": _group(rows, lambda row: row["mode"] == "individual_collective"),
            "collective_only": _group(rows, lambda row: row["mode"] == "collective_only"),
            "fusion_active": _group(rows, lambda row: row["fusion_active"] == "1"),
            "fusion_inactive": _group(rows, lambda row: row["fusion_active"] == "0"),
        },
        "notes": [
            "Un intervalle contenant zéro ne démontre aucune supériorité.",
            "Le sous-groupe avec ajustement individuel est trop petit pour conclure.",
            "La comparaison legacy est descriptive : aucun intervalle apparié legacy n'est calculé ici.",
        ],
    }
    target = Path(args.output)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
