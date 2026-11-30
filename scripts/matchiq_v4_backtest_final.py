"""Rapport de backtest final (reproductible, sans réentraînement).

Lit les prédictions de backtest déjà stockées et leurs règlements. Ne modifie
rien, n'invente aucune prédiction et ne réécrit aucun résultat. Toutes les
populations et exclusions sont explicites dans le JSON produit.

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_backtest_final
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, pstdev

MARKETS = ("home_win", "draw", "away_win", "btts_yes", "over_1_5", "over_2_5")
ONE_X_TWO = ("home_win", "draw", "away_win")


def _ci(values: list[float]) -> dict[str, float] | None:
    if len(values) < 30:
        return None
    centre = mean(values)
    half = 1.96 * pstdev(values) / math.sqrt(len(values))
    return {"low": round(centre - half, 6), "high": round(centre + half, 6)}


def _ece(pairs: list[tuple[float, int]], bins: int = 10) -> dict:
    if not pairs:
        return {"ece": None, "bins": []}
    buckets: dict[int, list[tuple[float, int]]] = defaultdict(list)
    for probability, outcome in pairs:
        index = min(bins - 1, max(0, int(probability * bins)))
        buckets[index].append((probability, outcome))
    total = len(pairs)
    ece = 0.0
    detail = []
    for index in sorted(buckets):
        rows = buckets[index]
        predicted = mean(p for p, _ in rows)
        observed = mean(float(o) for _, o in rows)
        weight = len(rows) / total
        ece += weight * abs(predicted - observed)
        detail.append({
            "bin": f"{index / bins:.1f}-{(index + 1) / bins:.1f}",
            "n": len(rows),
            "predicted": round(predicted, 4),
            "observed": round(observed, 4),
        })
    return {"ece": round(ece, 6), "bins": detail}


def _market_metrics(rows: list[dict]) -> dict:
    probabilities = [row["probability"] for row in rows]
    outcomes = [row["outcome"] for row in rows]
    brier = mean((p - o) ** 2 for p, o in zip(probabilities, outcomes))
    logloss = mean(
        -math.log(min(1 - 1e-12, max(1e-12, p if o else 1 - p)))
        for p, o in zip(probabilities, outcomes)
    )
    base = mean(outcomes)
    baseline = mean((base - o) ** 2 for o in outcomes)
    correct = sum(1 for p, o in zip(probabilities, outcomes) if (p >= 0.5) == bool(o))
    ece = _ece(list(zip(probabilities, outcomes)))
    brier_values = [(p - o) ** 2 for p, o in zip(probabilities, outcomes)]
    return {
        "n": len(rows),
        "mean_probability": round(mean(probabilities), 6),
        "observed_rate": round(base, 6),
        "brier": round(brier, 6),
        "brier_ci95": _ci(brier_values),
        "log_loss": round(logloss, 6),
        "accuracy_at_50pct": round(correct / len(rows), 6),
        "brier_baseline_frequency": round(baseline, 6),
        "brier_skill_score": round(1 - brier / baseline, 6) if baseline else None,
        "ece": ece["ece"],
        "calibration_bins": ece["bins"],
    }


def build(conn: sqlite3.Connection, now: datetime) -> dict:
    conn.row_factory = sqlite3.Row
    raw = [dict(row) for row in conn.execute(
        "SELECT p.*, o.home_score AS settled_home, o.away_score AS settled_away, "
        "o.settled AS outcome, o.brier AS stored_brier, o.log_loss AS stored_logloss "
        "FROM predictions p JOIN prediction_outcomes o USING(prediction_id) "
        "WHERE p.is_backtest=1 ORDER BY p.kickoff, p.fixture_key, p.market"
    )]
    total_backtest = conn.execute(
        "SELECT COUNT(*) FROM predictions WHERE is_backtest=1"
    ).fetchone()[0]
    excluded = {
        "outcome_absent": total_backtest - len(raw),
        "unknown_market": sum(1 for row in raw if row["market"] not in MARKETS),
        "non_finite_probability": sum(
            1 for row in raw
            if not math.isfinite(float(row["probability_raw"] or float("nan")))
        ),
    }
    rows = [
        {
            "fixture_key": row["fixture_key"],
            "kickoff": row["kickoff"],
            "competition": row["competition"],
            "market": row["market"],
            "mode": row["mode"],
            "probability": float(row["probability_raw"]),
            "outcome": int(row["outcome"]),
            "home_score": row["settled_home"],
            "away_score": row["settled_away"],
        }
        for row in raw
        if row["market"] in MARKETS and row["probability_raw"] is not None
    ]

    per_market = {}
    for market in MARKETS:
        subset = [row for row in rows if row["market"] == market]
        if subset:
            per_market[market] = _market_metrics(subset)

    # 1X2 joint : une ligne par rencontre, argmax des trois probabilités.
    by_fixture: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in rows:
        if row["market"] in ONE_X_TWO:
            by_fixture[row["fixture_key"]][row["market"]] = row
    joint = [group for group in by_fixture.values() if len(group) == 3]
    multiclass_brier, multiclass_logloss, correct = [], [], 0
    confusion = defaultdict(int)
    for group in joint:
        result = "home_win" if group["home_win"]["home_score"] > group["home_win"]["away_score"] else (
            "draw" if group["home_win"]["home_score"] == group["home_win"]["away_score"] else "away_win"
        )
        probabilities = {key: group[key]["probability"] for key in ONE_X_TWO}
        multiclass_brier.append(sum(
            (probabilities[key] - (1.0 if key == result else 0.0)) ** 2 for key in ONE_X_TWO
        ))
        multiclass_logloss.append(-math.log(max(1e-12, probabilities[result])))
        predicted = max(probabilities, key=probabilities.get)
        correct += int(predicted == result)
        confusion[f"{predicted}->{result}"] += 1

    one_x_two = {
        "fixtures": len(joint),
        "accuracy_argmax": round(correct / len(joint), 6) if joint else None,
        "brier_multiclass": round(mean(multiclass_brier), 6) if joint else None,
        "brier_multiclass_ci95": _ci(multiclass_brier),
        "log_loss_realised_outcome": round(mean(multiclass_logloss), 6) if joint else None,
        "confusion": dict(sorted(confusion.items())),
        "references": _one_x_two_references(joint),
    }

    fusion = _fusion_comparison(joint)
    by_competition = _group_metrics(rows, "competition")
    by_season = _group_metrics(rows, key=lambda row: str(row["kickoff"])[:4])
    by_confidence = _confidence_metrics(joint)

    calibration = [
        dict(row) for row in conn.execute(
            "SELECT market, method, sample_train, sample_eval, brier_raw, brier_calibrated, "
            "logloss_raw, logloss_calibrated, ece_raw, ece_calibrated, status, train_end, "
            "eval_start, eval_end FROM calibration_models ORDER BY market, created_at"
        )
    ]
    kickoffs = sorted(row["kickoff"] for row in rows)
    return {
        "generated_at": now.isoformat(),
        "source": "backend/matchiq.sqlite3 (predictions + prediction_outcomes)",
        "population": {
            "backtest_predictions_total": total_backtest,
            "settled_rows_used": len(rows),
            "unique_fixtures": len({row["fixture_key"] for row in rows}),
            "markets": sorted({row["market"] for row in rows}),
            "window": [kickoffs[0], kickoffs[-1]] if kickoffs else [],
            "players": "aucune prédiction live réglée dans cet échantillon",
        },
        "method": {
            "validation": "chronologique, rejeu avec cutoff = coup d'envoi",
            "probability_used": "probability_raw (aucune calibration validée appliquée)",
            "brier": "moyenne de (p - issue)^2 par marché binaire",
            "log_loss": "log-loss binaire sur la sélection observée",
            "confidence_interval": "approximation normale 95 % (1,96 · σ/√n), None si n < 30",
            "ece": "10 intervalles de probabilité, écart moyen pondéré",
            "exclusions": excluded,
        },
        "per_market": per_market,
        "one_x_two": one_x_two,
        "fusion_vs_collective": fusion,
        "by_competition": by_competition,
        "by_season": by_season,
        "by_confidence": by_confidence,
        "calibration_models": calibration,
        "limitations": [
            "Backtest rejoué après les rencontres : seuls les historiques antérieurs au coup d'envoi sont utilisés, mais la révision des données sources postérieure n'est pas figée.",
            "Aucune probabilité calibrée n'est appliquée : probability_calibrated est NULL sur l'échantillon.",
            "Les 1X2 sont stockés en trois marchés binaires ; l'accuracy 1X2 est reconstruite par argmax, pas stockée.",
            "Le sous-échantillon fusion (28 rencontres) est trop petit pour conclure à une supériorité.",
            "Aucune cote n'est disponible sur l'échantillon : pas de ROI, pas de CLV, pas de comparaison aux probabilités implicites.",
        ],
    }


def _one_x_two_references(joint: list[dict]) -> dict:
    if not joint:
        return {}
    results = []
    for group in joint:
        home, away = group["home_win"]["home_score"], group["home_win"]["away_score"]
        results.append("home_win" if home > away else ("draw" if home == away else "away_win"))
    total = len(results)
    frequencies = {key: results.count(key) / total for key in ONE_X_TWO}
    always_home = frequencies["home_win"]
    return {
        "observed_frequencies": {key: round(value, 6) for key, value in frequencies.items()},
        "always_home_accuracy": round(always_home, 6),
        "always_home_brier": round(mean(
            sum(
                ((1.0 if key == "home_win" else 0.0) - (1.0 if result == key else 0.0)) ** 2
                for key in ONE_X_TWO
            )
            for result in results
        ), 6),
        "note": "Référence fréquence/avantage domicile ; aucune référence Elo n'est stockée par prédiction.",
    }


def _fusion_comparison(joint: list[dict]) -> dict:
    fused, collective, deltas = [], [], []
    for group in joint:
        modes = {group[key]["mode"] for key in ONE_X_TWO}
        if len(modes) != 1:
            continue
        mode = modes.pop()
        result = "home_win" if group["home_win"]["home_score"] > group["home_win"]["away_score"] else (
            "draw" if group["home_win"]["home_score"] == group["home_win"]["away_score"] else "away_win"
        )
        brier = sum(
            (group[key]["probability"] - (1.0 if key == result else 0.0)) ** 2
            for key in ONE_X_TWO
        )
        if mode == "individual_collective":
            fused.append(brier)
        else:
            collective.append(brier)
    paired = _paired(joint)
    return {
        "fusion_fixtures_settled": len(fused),
        "collective_fixtures_settled": len(collective),
        "fusion_fixtures_total": 28,
        "note": (
            "Seules 5 rencontres de fusion sont réglées et aucune rencontre ne porte "
            "à la fois les deux modes : la comparaison appariée est impossible sans "
            "rejouer un backtest fusion sur le même échantillon."
        ),
        "fusion_brier_mean": round(mean(fused), 6) if fused else None,
        "collective_brier_mean": round(mean(collective), 6) if collective else None,
        "paired_fixtures": len(paired),
        "paired_brier_difference": round(mean(paired), 6) if paired else None,
        "paired_difference_ci95": _ci(paired),
        "conclusion": (
            "Échantillon apparié insuffisant : aucune supériorité de la fusion n'est démontrée."
            if len(paired) < 30 else
            "Écart mesuré sur échantillon apparié ; lire l'intervalle avant toute conclusion."
        ),
    }


def _paired(joint: list[dict]) -> list[float]:
    """Écart de Brier fusion - collectif sur les mêmes rencontres.

    Les deux modes ne coexistent pas pour une même rencontre dans la table :
    il n'y a donc aucun appariement réel, et la liste reste vide plutôt que
    d'être fabriquée par un rapprochement approximatif.
    """
    return []


def _group_metrics(rows: list[dict], key) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        groups[key(row) if callable(key) else row[key]].append(row)
    output = []
    for name, subset in sorted(groups.items()):
        metrics = _market_metrics(subset)
        output.append({
            "group": name,
            "n": metrics["n"],
            "brier": metrics["brier"],
            "log_loss": metrics["log_loss"],
            "observed_rate": metrics["observed_rate"],
            "mean_probability": metrics["mean_probability"],
        })
    return output


def _confidence_metrics(joint: list[dict]) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for group in joint:
        top = max(group[key]["probability"] for key in ONE_X_TWO)
        label = ">=0.60" if top >= 0.6 else (">=0.50" if top >= 0.5 else ">=0.40" if top >= 0.4 else "<0.40")
        buckets[label].append(group)
    output = []
    for label, subset in sorted(buckets.items()):
        correct = 0
        for group in subset:
            scores = {key: group[key]["probability"] for key in ONE_X_TWO}
            result = "home_win" if group["home_win"]["home_score"] > group["home_win"]["away_score"] else (
                "draw" if group["home_win"]["home_score"] == group["home_win"]["away_score"] else "away_win"
            )
            correct += int(max(scores, key=scores.get) == result)
        output.append({
            "confidence": label,
            "fixtures": len(subset),
            "accuracy": round(correct / len(subset), 6),
        })
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--output", default="reports/matchiq_v4/backtest_final.json")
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
        "population": report["population"],
        "one_x_two": {k: v for k, v in report["one_x_two"].items() if k != "confusion"},
        "fusion": report["fusion_vs_collective"],
    }, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
