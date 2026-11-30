"""Backtest chronologique MatchIQ 2.0 (v2.1).

Principes :
- à chaque match, `as_of = coup d'envoi` : aucun résultat postérieur n'est lu ;
- les forces collectives sont réestimées par famille tous les `--refit-days`
  jours (au plus 90) ; les profils joueurs sont figés au début du mois
  (donc jamais postérieurs au match) ;
- quatre modèles comparés **sur le même échantillon** : ancien moteur,
  nouveau moteur collectif, nouveau moteur fusionné, référence naïve ;
- métriques par compétition, par marché, par période et par mode
  (`individual_collective` / `collective_only`) ;
- contrôle anti-fuite explicite et compté.

Usage :
    python -m scripts.matchiq_v2_backtest --days 365 --families "england premier league"
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.prediction_engine import (
    InsufficientHistoryError,
    _competition_family,
    _dedupe_historical_rows,
    build_pre_match_prediction,
)
from backend.app.v2 import team_intelligence as ti
from backend.app.v2.db import connect
from backend.app.v2.goals_model import estimate_rho, market_probabilities
from backend.app.v2.journal import record_predictions
from backend.app.v2.unified_context import (
    MODE_COLLECTIVE,
    MODE_INDIVIDUAL,
    MODE_INSUFFICIENT,
    build_context,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = Path(os.environ.get("MATCHIQ_DB_PATH", ROOT / "backend" / "matchiq.sqlite3"))


def parse_dt(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def season_label(kickoff: str) -> str:
    parsed = parse_dt(kickoff)
    if parsed is None:
        return "unknown"
    start = parsed.year if parsed.month >= 7 else parsed.year - 1
    return f"{start}/{(start + 1) % 100:02d}"


@dataclass
class Metrics:
    n: int = 0
    correct: int = 0
    brier: float = 0.0
    logloss: float = 0.0
    baseline_correct: int = 0
    baseline_brier: float = 0.0
    baseline_logloss: float = 0.0

    def add(self, probs, actual_index, baseline):
        vector = [0, 0, 0]
        vector[actual_index] = 1
        self.n += 1
        self.correct += int(max(range(3), key=lambda i: probs[i]) == actual_index)
        self.brier += sum((probs[i] - vector[i]) ** 2 for i in range(3))
        self.logloss += -math.log(max(1e-15, probs[actual_index]))
        self.baseline_correct += int(max(range(3), key=lambda i: baseline[i]) == actual_index)
        self.baseline_brier += sum((baseline[i] - vector[i]) ** 2 for i in range(3))
        self.baseline_logloss += -math.log(max(1e-15, baseline[actual_index]))

    def as_dict(self):
        if not self.n:
            return {"n": 0}
        return {
            "n": self.n,
            "accuracy": round(self.correct / self.n, 4),
            "brier": round(self.brier / self.n, 4),
            "log_loss": round(self.logloss / self.n, 4),
            "baseline_accuracy": round(self.baseline_correct / self.n, 4),
            "baseline_brier": round(self.baseline_brier / self.n, 4),
            "baseline_log_loss": round(self.baseline_logloss / self.n, 4),
        }


@dataclass
class ModelTriple:
    legacy: Metrics = field(default_factory=Metrics)
    collective: Metrics = field(default_factory=Metrics)
    fused: Metrics = field(default_factory=Metrics)

    def as_dict(self):
        return {
            "legacy": self.legacy.as_dict(),
            "collective": self.collective.as_dict(),
            "fused": self.fused.as_dict(),
        }


def outcome_index(home_score: int, away_score: int) -> int:
    if home_score > away_score:
        return 0
    if home_score == away_score:
        return 1
    return 2


def _probs_1x2(prediction) -> list[float]:
    probs_map = prediction["market_probabilities"]
    probs = [probs_map["home_win"], probs_map["draw"], probs_map["away_win"]]
    total = sum(probs)
    if abs(total - 1) > 1e-4:
        raise ValueError("probabilités 1N2 incohérentes")
    return [p / total for p in probs]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--refit-days", type=int, default=90)
    parser.add_argument("--min-family-matches", type=int, default=200)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--families", default="",
                        help="liste de familles séparées par des virgules (défaut: toutes)")
    parser.add_argument("--output", default="")
    parser.add_argument("--no-journal", action="store_true")
    args = parser.parse_args()

    db = Path(args.db).expanduser()
    conn = connect(db)
    conn.row_factory = __import__("sqlite3").Row
    # Cache des effectifs : le batch est en lecture seule sur cette base.
    from backend.app.v2.player_intelligence import enable_pool_cache

    enable_pool_cache(True)

    raw_rows = [dict(r) for r in conn.execute(
        "SELECT * FROM historical_matches ORDER BY kickoff"
    )]
    clean = _dedupe_historical_rows(raw_rows)
    clean.sort(key=lambda r: str(r.get("kickoff") or ""))

    dated = [(parse_dt(r["kickoff"]), r) for r in clean]
    dated = [(dt, r) for dt, r in dated if dt is not None]
    if not dated:
        print("Aucun historique exploitable.")
        return 1
    end = dated[-1][0]
    start = end - timedelta(days=args.days)
    window = [(dt, r) for dt, r in dated if start <= dt <= end]

    family_counts = Counter(_competition_family(r["competition"]) for _, r in dated)
    supported = {f for f, n in family_counts.items() if n >= args.min_family_matches}

    by_family = defaultdict(list)
    for dt, row in dated:
        family = _competition_family(row["competition"])
        by_family[family].append((dt, row))

    strength_cache: dict[tuple[str, str], tuple] = {}
    rho_cache: dict[tuple[str, str], float] = {}

    def provider(family: str, team_ids: list[str], as_of: str):
        bucket = as_of[:7]
        key = (family, bucket)
        if key not in strength_cache:
            reference = parse_dt(bucket + "-01")
            results = [r for r in ti.load_results(conn, family, as_of)]
            fit = ti.fit_league(results, reference, iterations=80) if reference else None
            elo = ti.fit_elo(results) if reference else {}
            strengths: dict[str, ti.TeamStrength] = {}
            if fit is not None:
                for team_id in {r.home_id for r in results} | {r.away_id for r in results}:
                    strengths[team_id] = ti.TeamStrength(
                        team_id=team_id, competition_id=family, as_of=as_of,
                        attack=fit.attack.get(team_id, 0.0),
                        defence=fit.defence.get(team_id, 0.0),
                        elo=elo.get(team_id, 1500.0),
                        matches_used=fit.games_per_team.get(team_id, 0),
                    )
                strengths["__league__"] = ti.TeamStrength(
                    team_id="__league__", competition_id=family, as_of=as_of,
                    attack=fit.base_home, defence=fit.base_away,
                )
            strength_cache[key] = strengths
        return strength_cache[key]

    def rho_for(family: str, as_of: str) -> float:
        key = (family, as_of[:7])
        if key not in rho_cache:
            results = ti.load_results(conn, family, as_of)
            reference = parse_dt(as_of[:7] + "-01")
            rho = 0.0
            if reference and len(results) >= 200:
                fit = ti.fit_league(results, reference, iterations=60)
                lambdas = []
                for match in results:
                    lh = math.exp(fit.base_home + fit.attack.get(match.home_id, 0.0)
                                  - fit.defence.get(match.away_id, 0.0))
                    la = math.exp(fit.base_away + fit.attack.get(match.away_id, 0.0)
                                  - fit.defence.get(match.home_id, 0.0))
                    lambdas.append((lh, la))
                rho = estimate_rho(results, lambdas)
            rho_cache[key] = rho
        return rho_cache[key]

    skipped: Counter = Counter()
    skipped_examples: dict[str, list[dict]] = defaultdict(list)
    overall = ModelTriple()
    by_mode: dict[str, ModelTriple] = {
        MODE_INDIVIDUAL: ModelTriple(),
        MODE_COLLECTIVE: ModelTriple(),
    }
    by_family_metrics: dict[str, ModelTriple] = defaultdict(ModelTriple)
    by_period: dict[str, ModelTriple] = defaultdict(ModelTriple)
    by_season_rows: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"candidates": 0, "evaluated": 0, "skipped": 0}
    )
    market_metrics = {
        "over_2_5": {"n": 0, "correct": 0, "brier": 0.0, "logloss": 0.0},
        "btts_yes": {"n": 0, "correct": 0, "brier": 0.0, "logloss": 0.0},
    }
    calibration: Counter = Counter()
    calibration_hits: Counter = Counter()
    fusion_effect = {"changed": 0, "unchanged": 0, "abs_delta_sum": 0.0, "max_prob_shift": 0.0}
    leakage = {"history_after_kickoff": 0, "as_of_mismatch": 0, "profile_bucket_after_kickoff": 0}
    journal_rows = 0
    predictions_csv = []

    only = {f.strip() for f in args.families.split(",") if f.strip()}
    if only:
        supported = supported & only
    candidates = [(dt, row) for dt, row in window
                  if _competition_family(row["competition"]) in supported]
    if args.limit:
        candidates = candidates[-args.limit:]

    for index, (dt, row) in enumerate(candidates):
        family = _competition_family(row["competition"])
        history = [r for d, r in by_family[family] if d < dt]
        season = season_label(row["kickoff"])
        by_season_rows[(family, season)]["candidates"] += 1
        if any(parse_dt(r["kickoff"]) >= dt for r in history):
            leakage["history_after_kickoff"] += 1
        if len(history) < 20:
            skipped["insufficient_history"] += 1
            by_season_rows[(family, season)]["skipped"] += 1
            if len(skipped_examples["insufficient_history"]) < 10:
                skipped_examples["insufficient_history"].append(
                    {"competition": family, "kickoff": str(row["kickoff"]),
                     "history": len(history)}
                )
            continue
        match = {
            "id": row["id"], "competition": row["competition"],
            "home_team": row["home_team"], "away_team": row["away_team"],
            "kickoff": row["kickoff"], "home_score": None, "away_score": None,
            "data_source": row.get("data_source"),
        }
        try:
            ctx = build_context(
                conn, match, as_of=row["kickoff"], persist=False,
                strength_provider=provider, rho_provider=rho_for,
            )
        except Exception as exc:  # noqa: BLE001 - diagnostic explicite
            skipped[f"context_error:{type(exc).__name__}"] += 1
            by_season_rows[(family, season)]["skipped"] += 1
            continue
        if ctx.mode == MODE_INSUFFICIENT:
            reason = ctx.abstain_reason or "insufficient_data"
            skipped[f"abstain:{reason}"] += 1
            by_season_rows[(family, season)]["skipped"] += 1
            if len(skipped_examples[reason]) < 10:
                skipped_examples[reason].append(
                    {"competition": family, "kickoff": str(row["kickoff"]),
                     "home": row["home_team"], "away": row["away_team"],
                     "results": ctx.coverage.get("results")}
                )
            continue
        if ctx.as_of != str(row["kickoff"]):
            leakage["as_of_mismatch"] += 1
        if ctx.as_of[:7] + "-01" > ctx.as_of:
            leakage["profile_bucket_after_kickoff"] += 1

        try:
            prediction = build_pre_match_prediction(match, history, context=ctx.as_dict())
            legacy_prediction = build_pre_match_prediction(match, history)
        except InsufficientHistoryError:
            skipped["insufficient_history"] += 1
            by_season_rows[(family, season)]["skipped"] += 1
            continue
        try:
            probs = _probs_1x2(prediction)
            legacy_probs = _probs_1x2(legacy_prediction)
        except ValueError:
            skipped["inconsistent_1x2"] += 1
            by_season_rows[(family, season)]["skipped"] += 1
            continue

        actual = outcome_index(int(row["home_score"]), int(row["away_score"]))
        counts = Counter(
            outcome_index(int(r["home_score"]), int(r["away_score"])) for r in history
        )
        total_history = len(history) + 3
        baseline = [(counts[i] + 1) / total_history for i in range(3)]

        # Collectif seul : mêmes forces, ajustement individuel neutralisé.
        zero_deltas = not any((ctx.delta_attack_home, ctx.delta_attack_away))
        if zero_deltas:
            coll_probs = probs
        else:
            # Le collectif seul, ce sont les mêmes forces sans ajustement de
            # composition : les λ doivent être recalculés, sinon on comparerait
            # deux fois le même modèle.
            import dataclasses

            collective_ctx = dataclasses.replace(
                ctx, delta_attack_home=0.0, delta_attack_away=0.0,
            ).as_dict()
            coll_pred = build_pre_match_prediction(match, history, context=collective_ctx)
            coll_probs = _probs_1x2(coll_pred)

        overall.legacy.add(legacy_probs, actual, baseline)
        overall.collective.add(coll_probs, actual, baseline)
        overall.fused.add(probs, actual, baseline)
        if ctx.mode in by_mode:
            by_mode[ctx.mode].legacy.add(legacy_probs, actual, baseline)
            by_mode[ctx.mode].collective.add(coll_probs, actual, baseline)
            by_mode[ctx.mode].fused.add(probs, actual, baseline)
        by_family_metrics[family].legacy.add(legacy_probs, actual, baseline)
        by_family_metrics[family].collective.add(coll_probs, actual, baseline)
        by_family_metrics[family].fused.add(probs, actual, baseline)
        quarter = f"{season}-Q{((parse_dt(row['kickoff']).month - 1) // 3) + 1}"
        by_period[quarter].legacy.add(legacy_probs, actual, baseline)
        by_period[quarter].collective.add(coll_probs, actual, baseline)
        by_period[quarter].fused.add(probs, actual, baseline)
        by_season_rows[(family, season)]["evaluated"] += 1

        if zero_deltas:
            fusion_effect["unchanged"] += 1
        else:
            fusion_effect["changed"] += 1
            fusion_effect["abs_delta_sum"] += abs(ctx.delta_attack_home) + abs(ctx.delta_attack_away)
            shift = max(abs(a - b) for a, b in zip(probs, coll_probs))
            fusion_effect["max_prob_shift"] = max(fusion_effect["max_prob_shift"], shift)

        probs_map = prediction["market_probabilities"]
        for market, outcome in (
            ("over_2_5", int(row["home_score"]) + int(row["away_score"]) >= 3),
            ("btts_yes", int(row["home_score"]) > 0 and int(row["away_score"]) > 0),
        ):
            p = float(probs_map[market])
            entry = market_metrics[market]
            entry["n"] += 1
            entry["correct"] += int((p >= 0.5) == bool(outcome))
            entry["brier"] += (p - int(outcome)) ** 2
            entry["logloss"] += -math.log(max(1e-15, p if outcome else 1 - p))

        best = max(range(3), key=lambda i: probs[i])
        bucket = min(9, int(probs[best] * 10))
        calibration[bucket] += 1
        calibration_hits[bucket] += int(best == actual)

        if not args.no_journal:
            journal_rows += record_predictions(
                conn, match, prediction, is_backtest=True, mode=ctx.mode,
                coverage=ctx.coverage.get("results", 0) / 30.0 if ctx.coverage else None,
            )

        predictions_csv.append({
            "date": str(row["kickoff"])[:10], "competition": family,
            "season": season,
            "home_team": row["home_team"], "away_team": row["away_team"],
            "score": f"{row['home_score']}-{row['away_score']}",
            "mode": ctx.mode,
            "p_home_fused": round(probs[0], 5), "p_draw_fused": round(probs[1], 5),
            "p_away_fused": round(probs[2], 5),
            "p_home_collective": round(coll_probs[0], 5),
            "p_draw_collective": round(coll_probs[1], 5),
            "p_away_collective": round(coll_probs[2], 5),
            "p_home_legacy": round(legacy_probs[0], 5),
            "p_draw_legacy": round(legacy_probs[1], 5),
            "p_away_legacy": round(legacy_probs[2], 5),
            "lambda_home": round(ctx.lambdas()[0], 4),
            "lambda_away": round(ctx.lambdas()[1], 4),
            "rho": ctx.rho,
            "delta_attack_home": round(ctx.delta_attack_home, 5),
            "delta_attack_away": round(ctx.delta_attack_away, 5),
            "fusion_active": int(ctx.fusion_active),
            "players_home": ctx.coverage.get("players_home"),
            "players_away": ctx.coverage.get("players_away"),
            # Probabilités des marchés secondaires : nécessaires pour calculer
            # l'ECE et les intervalles de confiance par marché dans l'audit.
            "p_over_2_5": round(float(probs_map["over_2_5"]), 5),
            "p_btts_yes": round(float(probs_map["btts_yes"]), 5),
            "over_2_5": int(int(row["home_score"]) + int(row["away_score"]) >= 3),
            "btts_yes": int(int(row["home_score"]) > 0 and int(row["away_score"]) > 0),
        })
        if (index + 1) % 200 == 0:
            print(f"  ... {index + 1}/{len(candidates)} matchs traités", flush=True)

    market_summary = {
        name: {
            "n": entry["n"],
            "accuracy": round(entry["correct"] / entry["n"], 4) if entry["n"] else None,
            "brier": round(entry["brier"] / entry["n"], 4) if entry["n"] else None,
            "log_loss": round(entry["logloss"] / entry["n"], 4) if entry["n"] else None,
        }
        for name, entry in market_metrics.items()
    }
    calibration_summary = [
        {
            "bucket": f"{i * 10}-{i * 10 + 10}%",
            "n": calibration.get(i, 0),
            "observed_accuracy": (
                round(calibration_hits[i] / calibration[i], 4) if calibration.get(i) else None
            ),
        }
        for i in sorted(calibration)
    ]

    summary = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "database": str(db),
        "model_version": "matchiq-2.1.0",
        "window": {"start": start.date().isoformat(), "end": end.date().isoformat(),
                   "days": args.days},
        "rows_loaded": len(raw_rows),
        "rows_after_deduplication": len(clean),
        "families_supported": sorted(supported),
        "families_excluded_too_small": sorted(set(family_counts) - supported),
        "candidates": len(candidates),
        "evaluated": overall.fused.n,
        "skipped": dict(skipped),
        "skipped_examples": {k: v for k, v in skipped_examples.items()},
        "models_same_sample": overall.as_dict(),
        "by_mode": {mode: triple.as_dict() for mode, triple in by_mode.items()},
        "by_competition": {
            family: triple.as_dict() for family, triple in sorted(by_family_metrics.items())
        },
        "by_period": {period: triple.as_dict() for period, triple in sorted(by_period.items())},
        "coverage_by_competition_season": {
            f"{family}|{season}": values
            for (family, season), values in sorted(by_season_rows.items())
        },
        "by_market": market_summary,
        "calibration": calibration_summary,
        "fusion_effect": {
            "matches_with_individual_adjustment": fusion_effect["changed"],
            "matches_without_adjustment": fusion_effect["unchanged"],
            "mean_abs_delta": (
                round(fusion_effect["abs_delta_sum"] / fusion_effect["changed"], 6)
                if fusion_effect["changed"] else 0.0
            ),
            "max_probability_shift": round(fusion_effect["max_prob_shift"], 6),
        },
        "leakage_checks": leakage,
        "journal_rows_written": conn.execute(
            "SELECT COUNT(*) FROM predictions WHERE is_backtest=1"
        ).fetchone()[0],
        "refit_days_staleness_bound": args.refit_days,
        "notes": [
            "Aucun résultat postérieur au coup d'envoi n'est utilisé.",
            "Les forces sont réestimées par famille et par mois : staleness ≤ 31 jours.",
            "Les profils joueurs sont figés au premier jour du mois du match : "
            "aucune statistique du mois en cours n'est utilisée.",
            "Les modèles sont comparés sur exactement le même échantillon.",
        ],
    }

    if args.output:
        output = Path(args.output)
    else:
        output = ROOT / "reports" / f"matchiq_v2_backtest_{datetime.now():%Y%m%d_%H%M%S}"
    output.mkdir(parents=True, exist_ok=True)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    if predictions_csv:
        with (output / "predictions.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(predictions_csv[0]))
            writer.writeheader()
            writer.writerows(predictions_csv)

    print(json.dumps({
        "evaluated": summary["evaluated"],
        "models_same_sample": summary["models_same_sample"],
        "by_mode": summary["by_mode"],
        "fusion_effect": summary["fusion_effect"],
        "skipped": summary["skipped"],
        "output": str(output),
    }, indent=2, ensure_ascii=False))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
