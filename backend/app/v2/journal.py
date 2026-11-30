"""Journal immuable des prédictions (L7).

Règles :
- une prédiction est écrite AVANT le coup d'envoi, avec sa version de modèle,
  son cutoff de données et son intervalle ;
- une prédiction passée n'est jamais réécrite : une nouvelle version crée de
  nouvelles lignes ;
- le règlement est idempotent et ne modifie que `prediction_outcomes` ;
- le backtest écrit avec `is_backtest=1` pour ne pas polluer le journal réel.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from backend.app.v2.goals_model import selection_settles

JOURNAL_MARKETS = (
    "home_win", "draw", "away_win",
    "over_1_5", "over_2_5", "btts_yes",
)
MODEL_NAME = "MatchIQ Unified"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _started(kickoff: str, now: datetime | None = None) -> bool:
    """Vrai si le coup d'envoi est déjà passé (ou inconnu)."""
    try:
        parsed = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    reference = now or datetime.now(timezone.utc)
    return parsed <= reference


def fixture_key(match: dict[str, Any]) -> str:
    """Clé stable d'un match, indépendante des sources."""
    raw = "|".join(
        str(match.get(key) or "")
        for key in ("competition", "home_team", "away_team")
    )
    day = str(match.get("kickoff") or "")[:10]
    return hashlib.sha256(f"{raw}|{day}".encode("utf-8")).hexdigest()[:24]


def record_predictions(
    conn: sqlite3.Connection,
    match: dict[str, Any],
    prediction: dict[str, Any],
    *,
    markets: Sequence[str] = JOURNAL_MARKETS,
    is_backtest: bool = False,
    mode: str | None = None,
    coverage: float | None = None,
    intervals: dict[str, tuple[float, float]] | None = None,
) -> int:
    """Enregistre les probabilités 1N2/buts. Retourne le nombre de lignes écrites."""
    probabilities = prediction.get("market_probabilities") or {}
    labels = prediction.get("market_labels") or {}
    model = prediction.get("model") or {}
    version = str(model.get("version") or model.get("name") or "unversioned")
    kickoff = str(match.get("kickoff") or "")
    if not is_backtest and _started(kickoff):
        # Une prédiction live ne peut pas être créée après le coup d'envoi :
        # sinon elle serait « pré-match » sur un match déjà commencé.
        return 0
    cutoff = str(model.get("training_cutoff") or kickoff)
    key = fixture_key(match)
    created = _now()
    written = 0

    for market in markets:
        probability = probabilities.get(market)
        if probability is None:
            continue
        low, high = (intervals or {}).get(market, (None, None))
        try:
            exists = conn.execute(
                "SELECT 1 FROM predictions WHERE fixture_key=? AND market=? AND selection=? "
                "AND model_version=? AND is_backtest=?",
                (key, market, market, version, int(is_backtest)),
            ).fetchone()
        except sqlite3.OperationalError:
            return 0
        if exists:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO predictions"
            "(prediction_id, fixture_key, match_id, competition, home_team, away_team, kickoff, "
            "market, selection, label, probability_raw, probability_calibrated, probability_low, "
            "probability_high, fair_odds, model_name, model_version, mode, data_coverage, "
            "inputs_cutoff, created_at, is_backtest) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex, key, str(match.get("id") or ""), match.get("competition"),
                match.get("home_team"), match.get("away_team"), kickoff,
                market, market, labels.get(market, market),
                float(probability), None, low, high,
                round(1.0 / float(probability), 3) if probability else None,
                MODEL_NAME, version, mode, coverage, cutoff, created, int(is_backtest),
            ),
        )
        written += 1
    conn.commit()
    return written


def settle_fixture(
    conn: sqlite3.Connection, match: dict[str, Any], home_score: int, away_score: int
) -> int:
    """Règle toutes les prédictions d'un match. Idempotent."""
    key = fixture_key(match)
    rows = conn.execute(
        "SELECT p.prediction_id, p.market, p.selection, p.probability_raw "
        "FROM predictions p WHERE p.fixture_key=? AND p.is_backtest=0 "
        "AND NOT EXISTS (SELECT 1 FROM prediction_outcomes o "
        "WHERE o.prediction_id=p.prediction_id)",
        (key,),
    ).fetchall()
    settled_count = 0
    for row in rows:
        won = selection_settles(row["market"], row["selection"], home_score, away_score)
        if won is None:
            continue
        probability = float(row["probability_raw"])
        actual = 1.0 if won else 0.0
        brier = (probability - actual) ** 2
        log_loss = -math.log(max(1e-15, probability if won else 1.0 - probability))
        # Le champ historique `settled` stocke le résultat binaire :
        # 1 = sélection gagnante, 0 = sélection perdante. La présence de la
        # ligne prediction_outcomes indique, elle, que la prédiction est réglée.
        cursor = conn.execute(
            "INSERT OR IGNORE INTO prediction_outcomes"
            "(prediction_id, fixture_key, home_score, away_score, settled, brier, log_loss, settled_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (row["prediction_id"], key, int(home_score), int(away_score), int(won),
             round(brier, 6), round(log_loss, 6), _now()),
        )
        # Le retour historique de cette fonction compte les prédictions
        # évaluables, même si l'issue existait déjà. INSERT OR IGNORE garantit
        # qu'une reprise ne modifie ni score, ni métriques, ni settled_at.
        settled_count += 1
    conn.commit()
    return settled_count


def settle_all_finished(conn: sqlite3.Connection) -> dict[str, int]:
    """Règle les prédictions dont le match est terminé (appel manuel/cron)."""
    rows = conn.execute(
        "SELECT DISTINCT p.fixture_key, p.match_id, p.competition, p.home_team, p.away_team, "
        "p.kickoff FROM predictions p "
        "WHERE p.is_backtest=0 AND p.match_id <> '' "
        "AND NOT EXISTS (SELECT 1 FROM prediction_outcomes o "
        "WHERE o.prediction_id=p.prediction_id)"
    ).fetchall()
    stats = {"fixtures": 0, "settled": 0, "unresolved": 0}
    for row in rows:
        match = conn.execute(
            "SELECT home_score, away_score FROM matches WHERE id=?", (row["match_id"],)
        ).fetchone()
        if match is None or match["home_score"] is None or match["away_score"] is None:
            stats["unresolved"] += 1
            continue
        before = conn.execute(
            "SELECT COUNT(*) FROM prediction_outcomes WHERE fixture_key=?",
            (row["fixture_key"],),
        ).fetchone()[0]
        settle_fixture(
            conn,
            {"id": row["match_id"], "competition": row["competition"],
             "home_team": row["home_team"], "away_team": row["away_team"],
             "kickoff": row["kickoff"]},
            int(match["home_score"]), int(match["away_score"]),
        )
        after = conn.execute(
            "SELECT COUNT(*) FROM prediction_outcomes WHERE fixture_key=?",
            (row["fixture_key"],),
        ).fetchone()[0]
        stats["fixtures"] += 1
        stats["settled"] += max(0, int(after) - int(before))
    return stats


def settle_backtest(conn: sqlite3.Connection, *, limit: int = 60000) -> dict[str, int]:
    """Règle les prédictions de backtest à partir des résultats historiques.

    Sert uniquement à mesurer les modèles : les lignes réglées restent séparées
    par `is_backtest=1`, donc le journal live n'est pas touché.
    """
    rows = conn.execute(
        "SELECT p.prediction_id, p.fixture_key, p.market, p.selection, p.probability_raw "
        "FROM predictions p LEFT JOIN prediction_outcomes o "
        "ON o.prediction_id = p.prediction_id "
        "WHERE p.is_backtest=1 AND o.prediction_id IS NULL LIMIT ?",
        (limit,),
    ).fetchall()
    if not rows:
        return {"predictions": 0, "settled": 0, "missing_result": 0}
    scores: dict[str, tuple[int, int]] = {}
    for match in conn.execute(
        "SELECT competition, home_team, away_team, kickoff, home_score, away_score "
        "FROM historical_matches WHERE home_score IS NOT NULL AND away_score IS NOT NULL"
    ):
        scores[fixture_key(dict(match))] = (int(match["home_score"]), int(match["away_score"]))
    settled = missing = 0
    written = 0
    for row in rows:
        result = scores.get(row["fixture_key"])
        if result is None:
            missing += 1
            continue
        won = selection_settles(row["market"], row["selection"], result[0], result[1])
        if won is None:
            continue
        probability = float(row["probability_raw"])
        brier = (probability - (1.0 if won else 0.0)) ** 2
        log_loss = -math.log(max(1e-15, probability if won else 1.0 - probability))
        conn.execute(
            "INSERT OR REPLACE INTO prediction_outcomes"
            "(prediction_id, fixture_key, home_score, away_score, settled, brier, log_loss, settled_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (row["prediction_id"], row["fixture_key"], result[0], result[1], int(won),
             round(brier, 6), round(log_loss, 6), _now()),
        )
        settled += 1
        written += 1
    conn.commit()
    return {"predictions": len(rows), "settled": settled, "missing_result": missing,
            "written": written}


def _calibration_buckets(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        index = min(9, int(float(row["probability_raw"]) * 10))
        buckets.setdefault(index, []).append(row)
    result = []
    for index in sorted(buckets):
        group = buckets[index]
        predicted = sum(float(r["probability_raw"]) for r in group) / len(group)
        observed = sum(float(r["settled"]) for r in group) / len(group)
        result.append(
            {
                "bucket": f"{index * 10}-{index * 10 + 10}%",
                "n": len(group),
                "predicted": round(predicted, 4),
                "observed": round(observed, 4),
                "gap": round(observed - predicted, 4),
            }
        )
    return result


def journal_summary(
    conn: sqlite3.Connection, *, is_backtest: bool = False, limit: int = 5000
) -> dict[str, Any]:
    """Suivi réel : volume, exactitude, Brier, log loss, calibration."""
    rows = conn.execute(
        "SELECT p.prediction_id, p.market, p.selection, p.probability_raw, p.probability_low, "
        "p.probability_high, p.model_version, p.mode, p.data_coverage, p.competition, "
        "p.created_at, p.kickoff, o.settled, o.brier, o.log_loss "
        "FROM predictions p LEFT JOIN prediction_outcomes o ON o.prediction_id = p.prediction_id "
        "WHERE p.is_backtest=? ORDER BY p.created_at DESC LIMIT ?",
        (int(is_backtest), limit),
    ).fetchall()
    data = [dict(row) for row in rows]
    settled = [r for r in data if r["settled"] is not None]
    correct = sum(1 for r in settled if int(r["settled"]) == 1)
    brier = [float(r["brier"]) for r in settled if r["brier"] is not None]
    logloss = [float(r["log_loss"]) for r in settled if r["log_loss"] is not None]
    by_market: dict[str, dict[str, Any]] = {}
    for row in settled:
        entry = by_market.setdefault(
            row["market"], {"n": 0, "correct": 0, "brier": 0.0}
        )
        entry["n"] += 1
        entry["correct"] += int(row["settled"])
        entry["brier"] += float(row["brier"] or 0.0)
    for entry in by_market.values():
        entry["accuracy"] = round(entry["correct"] / entry["n"], 4) if entry["n"] else None
        entry["brier"] = round(entry["brier"] / entry["n"], 4) if entry["n"] else None
    return {
        "predictions": len(data),
        "settled": len(settled),
        "pending": len(data) - len(settled),
        "correct": correct,
        "accuracy": round(correct / len(settled), 4) if settled else None,
        "brier": round(sum(brier) / len(brier), 4) if brier else None,
        "log_loss": round(sum(logloss) / len(logloss), 4) if logloss else None,
        "by_market": by_market,
        "calibration": _calibration_buckets(settled),
        "is_backtest": bool(is_backtest),
    }
