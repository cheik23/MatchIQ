"""Calibration hors échantillon et registre des modèles (MatchIQ 3.0).

Règle non négociable : un modèle de calibration n'est enregistré avec le statut
`validated` que s'il **améliore** le Brier et le log loss sur une fenêtre
postérieure à celle d'entraînement. Sinon la ligne est enregistrée `rejected`
avec ses chiffres, pour que l'échec reste visible.

Aucune donnée synthétique n'est injectée ici : sans prédictions réglées, le
module retourne `insufficient_settled` et n'écrit rien.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

METHOD = "platt"
MIN_TRAIN = 300
MIN_EVAL = 100
MIN_BRIER_GAIN = 0.002
# Un marché est jugeable même sans transformation s'il est déjà calibré
# (ECE faible) et plus informatif que le taux de base (gain de Brier).
MIN_INFORMATIVENESS_GAIN = 0.005
MAX_ECE = 0.05


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _logit(value: float) -> float:
    p = min(max(float(value), 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _sigmoid(value: float) -> float:
    if value >= 0:
        z = math.exp(-value)
        return 1.0 / (1.0 + z)
    z = math.exp(value)
    return z / (1.0 + z)


def _platt(probability: float, a: float, b: float) -> float:
    return min(max(_sigmoid(a * _logit(probability) + b), 1e-6), 1 - 1e-6)


def _brier(samples: Sequence[dict[str, Any]], a: float, b: float) -> float:
    return sum(
        (_platt(row["probability"], a, b) - float(row["settled"])) ** 2 for row in samples
    ) / len(samples)


def _log_loss(samples: Sequence[dict[str, Any]], a: float, b: float) -> float:
    total = 0.0
    for row in samples:
        p = _platt(row["probability"], a, b)
        total -= math.log(p if int(row["settled"]) == 1 else 1 - p)
    return total / len(samples)


def _ece(samples: Sequence[dict[str, Any]], a: float, b: float) -> float:
    buckets: dict[int, list[dict[str, Any]]] = {}
    for row in samples:
        index = min(9, int(_platt(row["probability"], a, b) * 10))
        buckets.setdefault(index, []).append(row)
    total = 0.0
    for index, group in buckets.items():
        predicted = sum(_platt(r["probability"], a, b) for r in group) / len(group)
        observed = sum(float(r["settled"]) for r in group) / len(group)
        total += len(group) / len(samples) * abs(observed - predicted)
    return total


def fit_platt(
    samples: Sequence[dict[str, Any]], *, iterations: int = 100, ridge: float = 1e-3
) -> tuple[float, float]:
    """Ajuste p' = sigmoid(a·logit(p) + b) par Newton avec recherche linéaire.

    Les logits sont centrés-réduits avant l'ajustement : sans cela la matrice
    hessienne est mal conditionnée (les probabilités prennent peu de valeurs) et
    Newton diverge, ce qui dégraderait le score au lieu de l'améliorer. Les
    paramètres sont ensuite ramenés à l'échelle d'origine.
    """
    xs = [_logit(row["probability"]) for row in samples]
    ys = [float(row["settled"]) for row in samples]
    if not xs:
        return 1.0, 0.0
    mean = sum(xs) / len(xs)
    variance = sum((x - mean) ** 2 for x in xs) / len(xs)
    scale = math.sqrt(variance)
    if scale < 1e-9:
        # Aucune variation de probabilité : la pente n'est pas identifiable.
        return 1.0, 0.0
    zs = [(x - mean) / scale for x in xs]

    def nll(a: float, b: float) -> float:
        total = 0.0
        for z, y in zip(zs, ys):
            p = min(max(_sigmoid(a * z + b), 1e-6), 1 - 1e-6)
            total -= math.log(p if y == 1 else 1 - p)
        return total

    a, b = 1.0, 0.0
    current = nll(a, b)
    for _ in range(iterations):
        grad_a = grad_b = 0.0
        h_aa = h_ab = h_bb = 0.0
        for z, y in zip(zs, ys):
            p = _sigmoid(a * z + b)
            w = max(p * (1 - p), 1e-12)
            error = p - y
            grad_a += error * z
            grad_b += error
            h_aa += w * z * z
            h_ab += w * z
            h_bb += w
        h_aa += ridge
        h_bb += ridge
        det = h_aa * h_bb - h_ab * h_ab
        if abs(det) < 1e-14:
            break
        step_a = (h_bb * grad_a - h_ab * grad_b) / det
        step_b = (h_aa * grad_b - h_ab * grad_a) / det
        step = 1.0
        improved = False
        for _ in range(30):
            candidate = nll(a - step * step_a, b - step * step_b)
            if candidate <= current:
                a -= step * step_a
                b -= step * step_b
                current = candidate
                improved = True
                break
            step /= 2.0
        if not improved:
            break
        if abs(step * step_a) < 1e-9 and abs(step * step_b) < 1e-9:
            break

    slope = a / scale
    intercept = b - slope * mean
    return round(slope, 6), round(intercept, 6)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def load_samples(
    conn: sqlite3.Connection, market: str, *, is_backtest: int | None = None
) -> list[dict[str, Any]]:
    """Prédictions réglées d'un marché, triées chronologiquement par coup d'envoi."""
    if not (_has_table(conn, "predictions") and _has_table(conn, "prediction_outcomes")):
        return []
    clause = "" if is_backtest is None else " AND p.is_backtest=?"
    params: list[Any] = [market]
    if is_backtest is not None:
        params.append(int(is_backtest))
    rows = conn.execute(
        "SELECT p.prediction_id, p.probability_raw, p.kickoff, o.settled "
        "FROM predictions p JOIN prediction_outcomes o ON o.prediction_id = p.prediction_id "
        "WHERE p.market=? AND p.selection=p.market AND o.settled IS NOT NULL" + clause +
        " ORDER BY p.kickoff ASC, p.prediction_id ASC",
        params,
    ).fetchall()
    return [
        {"prediction_id": str(row["prediction_id"]),
         "probability": float(row["probability_raw"]), "settled": int(row["settled"]),
         "kickoff": row["kickoff"]}
        for row in rows
    ]


def calibrate_market(
    conn: sqlite3.Connection,
    market: str,
    *,
    is_backtest: int | None = None,
    train_frac: float = 0.6,
    min_train: int = MIN_TRAIN,
    min_eval: int = MIN_EVAL,
) -> dict[str, Any]:
    """Entraîne puis évalue hors échantillon, sans dupliquer une fenêtre inchangée."""
    samples = load_samples(conn, market, is_backtest=is_backtest)
    total = len(samples)
    if total < min_train + min_eval:
        return {
            "market": market,
            "status": "insufficient_settled",
            "samples": total,
            "required": min_train + min_eval,
            "written": False,
        }
    cut = max(min_train, int(total * train_frac))
    train, evaluation = samples[:cut], samples[cut:]
    if len(evaluation) < min_eval:
        return {
            "market": market, "status": "insufficient_eval", "samples": total,
            "train": len(train), "eval": len(evaluation), "written": False,
        }
    if len({row["settled"] for row in train}) < 2:
        return {"market": market, "status": "degenerate_train", "samples": total, "written": False}

    source = "live" if is_backtest == 0 else ("backtest" if is_backtest == 1 else "mixed")
    train_end = train[-1]["kickoff"] if train else None
    eval_start = evaluation[0]["kickoff"] if evaluation else None
    eval_end = evaluation[-1]["kickoff"] if evaluation else None
    fingerprint_payload = [
        (str(row.get("prediction_id") or ""), str(row.get("kickoff") or ""),
         float(row["probability"]), int(row["settled"]))
        for row in samples
    ]
    sample_fingerprint = hashlib.sha256(
        json.dumps(fingerprint_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    base_rate = sum(float(row["settled"]) for row in evaluation) / len(evaluation)
    baseline_brier = base_rate * (1.0 - base_rate)

    # Daily cron runs must be idempotent. Reuse an existing decision only
    # when source, chronological window AND the actual sample payload match.
    # A corrected probability/result changes the fingerprint and is reevaluated.
    has_calibration_table = _has_table(conn, "calibration_models")
    if has_calibration_table:
        existing_rows = conn.execute(
            "SELECT * FROM calibration_models WHERE market=? AND train_end=? "
            "AND eval_start=? AND eval_end=? ORDER BY created_at DESC",
            (market, train_end, eval_start, eval_end),
        ).fetchall()
        for existing in existing_rows:
            try:
                existing_parameters = json.loads(existing["parameters"] or "{}")
            except (TypeError, ValueError):
                continue
            if (
                existing_parameters.get("source") == source
                and existing_parameters.get("sample_fingerprint") == sample_fingerprint
            ):
                brier_raw_existing = float(existing["brier_raw"]) if existing["brier_raw"] is not None else None
                ece_raw_existing = float(existing["ece_raw"]) if existing["ece_raw"] is not None else None
                return {
                    "market": market,
                    "status": str(existing["status"]),
                    "method": str(existing["method"]),
                    "samples": total,
                    "train": len(train),
                    "eval": len(evaluation),
                    "parameters": existing_parameters,
                    "brier_raw": brier_raw_existing,
                    "brier_calibrated": existing["brier_calibrated"],
                    "baseline_brier": round(baseline_brier, 6),
                    "informative": (
                        brier_raw_existing is not None
                        and brier_raw_existing <= baseline_brier - MIN_INFORMATIVENESS_GAIN
                    ),
                    "already_calibrated": (
                        ece_raw_existing is not None and ece_raw_existing <= MAX_ECE
                    ),
                    "logloss_raw": existing["logloss_raw"],
                    "logloss_calibrated": existing["logloss_calibrated"],
                    "ece_raw": existing["ece_raw"],
                    "ece_calibrated": existing["ece_calibrated"],
                    "written": False,
                    "reused": True,
                }

    a, b = fit_platt(train)
    brier_raw = _brier(evaluation, 1.0, 0.0)
    brier_cal = _brier(evaluation, a, b)
    logloss_raw = _log_loss(evaluation, 1.0, 0.0)
    logloss_cal = _log_loss(evaluation, a, b)
    ece_raw = _ece(evaluation, 1.0, 0.0)
    ece_cal = _ece(evaluation, a, b)

    improves = brier_cal <= brier_raw - MIN_BRIER_GAIN and logloss_cal < logloss_raw
    informative = brier_raw <= baseline_brier - MIN_INFORMATIVENESS_GAIN
    already_calibrated = ece_raw <= MAX_ECE
    if improves:
        status, method, params = "validated", METHOD, {"a": a, "b": b, "method": METHOD}
        brier_used, logloss_used, ece_used = brier_cal, logloss_cal, ece_cal
    elif informative and already_calibrated:
        # Probabilités déjà calibrées et informatives : aucune transformation.
        status, method, params = "validated", "identity", {"a": 1.0, "b": 0.0, "method": "identity"}
        brier_used, logloss_used, ece_used = brier_raw, logloss_raw, ece_raw
    else:
        status, method, params = "rejected", METHOD, {"a": a, "b": b, "method": METHOD}
        brier_used, logloss_used, ece_used = brier_cal, logloss_cal, ece_cal

    params["source"] = source
    params["sample_fingerprint"] = sample_fingerprint
    result = {
        "market": market,
        "status": status,
        "method": method,
        "samples": total,
        "train": len(train),
        "eval": len(evaluation),
        "parameters": params,
        "brier_raw": round(brier_raw, 6),
        "brier_calibrated": round(brier_used, 6),
        "baseline_brier": round(baseline_brier, 6),
        "informative": informative,
        "already_calibrated": already_calibrated,
        "logloss_raw": round(logloss_raw, 6),
        "logloss_calibrated": round(logloss_used, 6),
        "ece_raw": round(ece_raw, 6),
        "ece_calibrated": round(ece_used, 6),
        "written": False,
        "reused": False,
    }
    if has_calibration_table:
        import uuid

        conn.execute(
            "INSERT INTO calibration_models (calibration_id, market, competition_family, method,"
            " train_end, eval_start, eval_end, sample_train, sample_eval, brier_raw,"
            " brier_calibrated, logloss_raw, logloss_calibrated, ece_raw, ece_calibrated,"
            " parameters, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex, market, None, method, train_end, eval_start, eval_end,
                len(train), len(evaluation), result["brier_raw"], result["brier_calibrated"],
                result["logloss_raw"], result["logloss_calibrated"], result["ece_raw"],
                result["ece_calibrated"], json.dumps(result["parameters"]), status, _now(),
            ),
        )
        conn.commit()
        result["written"] = True
    return result

def validated_models(
    conn: sqlite3.Connection, *, source: str = "live"
) -> dict[str, Any]:
    """Dernier calibrateur validé par marché, isolé par provenance.

    Les calibrations backtest/mixed ne doivent jamais influencer une décision
    opérationnelle. Le mode `all` est réservé aux écrans d'audit explicites.
    Les anciennes lignes sans provenance sont exclues par défaut (fail closed).
    """
    if source not in {"live", "backtest", "mixed", "all"}:
        raise ValueError("source must be live, backtest, mixed, or all")
    if not _has_table(conn, "calibration_models"):
        return {
            "status": "unavailable", "source": source,
            "validated_markets": [], "models": {},
        }
    rows = conn.execute(
        # `SELECT *` tolère les schémas de test antérieurs à l'ajout des
        # colonnes de log loss.
        "SELECT * FROM calibration_models WHERE status='validated' ORDER BY created_at DESC"
    ).fetchall()
    models: dict[str, Any] = {}
    for row in rows:
        try:
            parameters = json.loads(row["parameters"] or "{}")
        except (TypeError, ValueError):
            continue
        row_source = str(parameters.get("source") or "")
        if source != "all" and row_source != source:
            continue

        # Un modèle `identity` peut être correctement calibré sans apporter
        # de gain démontré : il ne suffit pas à publier une value.
        keys = set(row.keys())
        try:
            value_eligible = (
                "logloss_raw" in keys
                and "logloss_calibrated" in keys
                and str(row["method"] or "").casefold() != "identity"
                and float(row["brier_calibrated"]) < float(row["brier_raw"])
                and float(row["logloss_calibrated"]) < float(row["logloss_raw"])
            )
        except (TypeError, ValueError):
            value_eligible = False
        models.setdefault(row["market"], {
            "market": row["market"],
            "method": row["method"],
            "brier_raw": row["brier_raw"],
            "brier_calibrated": row["brier_calibrated"],
            "sample_eval": row["sample_eval"],
            "parameters": parameters,
            "created_at": row["created_at"],
            "value_eligible": value_eligible,
        })
    return {
        "status": "ok" if models else "absent",
        "source": source,
        "validated_markets": sorted(models),
        "value_eligible_markets": sorted(
            market for market, model in models.items() if model["value_eligible"]
        ),
        "models": models,
    }


def value_eligible_markets(models: dict[str, Any] | None) -> set[str]:
    """Marchés dont la calibration démontre un gain hors échantillon."""
    if not isinstance(models, dict):
        return set()
    return set(models.get("value_eligible_markets") or [])


def apply(probability: float, model: dict[str, Any] | None) -> float:
    """Applique un modèle validé ; sans modèle, la probabilité brute est rendue."""
    if not model:
        return float(probability)
    params = model.get("parameters") or {}
    return _platt(float(probability), float(params.get("a", 1.0)), float(params.get("b", 0.0)))


def run_all(conn: sqlite3.Connection, markets: Iterable[str]) -> list[dict[str, Any]]:
    return [calibrate_market(conn, market) for market in markets]
