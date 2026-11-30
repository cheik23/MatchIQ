"""Calcul et cache persistant des décisions à venir.

Le calcul complet reste la référence. Le cache évite de refaire, à chaque
affichage, la construction du contexte de toutes les rencontres. Il n'est
jamais une nouvelle source de probabilités : il restitue un calcul horodaté.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.prediction_engine import InsufficientHistoryError
from backend.app.v3.decision import build_decision
from backend.app.v3.learning import validated_models
from backend.app.v3.model_inputs import predict
from backend.app.v3.temporal import MATCH_WINDOW, match_end

DEFAULT_TTL_SECONDS = 300
# Toute évolution du moteur de décision doit invalider le cache : sans cette
# signature, un ancien verdict pourrait être resservi comme s'il était calculé
# avec le code courant.
# v3.3 : filtrage temporel strict et application des probabilités calibrées.
MODEL_SIGNATURE = "decision-engine-v3.3-calibrated-probabilities"

# Sources dont une écriture change le résultat d'une décision. Le fingerprint
# est volontairement bon marché (COUNT + MAX) : il doit rester négligeable
# devant le calcul, tout en détectant un ajout de cote, d'absence, de résultat
# ou de calibration.
FINGERPRINT_QUERIES = (
    ("matches", "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM matches"),
    ("odds", "SELECT COUNT(*), COALESCE(MAX(captured_at), '') FROM matchiq_odds_snapshots"),
    ("availability", "SELECT COUNT(*), COALESCE(MAX(observed_at), '') FROM availability_events"),
    ("calibration", "SELECT COUNT(*), COALESCE(MAX(created_at), '') FROM calibration_models"),
    ("history", "SELECT COUNT(*), COALESCE(MAX(kickoff), '') FROM historical_matches"),
)


def data_fingerprint(conn: sqlite3.Connection) -> str:
    """Empreinte des données qui déterminent une décision.

    Elle ne remplace pas l'horodatage : elle permet de distinguer un cache
    encore frais d'un cache devenu faux parce qu'une cote, une absence ou un
    historique a changé.
    """
    parts: list[str] = []
    for name, sql in FINGERPRINT_QUERIES:
        try:
            row = conn.execute(sql).fetchone()
            values = [str(item) for item in row] if row is not None else ["absent"]
        except sqlite3.Error:
            values = ["indisponible"]
        parts.append(name + "=" + "|".join(values))
    parts.append("model=" + MODEL_SIGNATURE)
    return hashlib.sha1(";".join(parts).encode("utf-8")).hexdigest()[:16]

RECOMMENDATION_ENGINE_SIGNATURE = "recommendations-v1"
RECOMMENDATION_FINGERPRINT_QUERIES = (
    ("matches", "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM matches"),
    ("odds_cache", "SELECT COUNT(*), COALESCE(MAX(captured_at), '') FROM matchiq_odds_cache"),
    ("availability", "SELECT COUNT(*), COALESCE(MAX(observed_at), '') FROM availability_events"),
    ("calibration", "SELECT COUNT(*), COALESCE(MAX(created_at), '') FROM calibration_models"),
    ("history", "SELECT COUNT(*), COALESCE(MAX(kickoff), '') FROM historical_matches"),
)


def recommendation_fingerprint(conn: sqlite3.Connection) -> str:
    """Empreinte des entrées du scan de recommandations.

    Le scan lit les cotes de `matchiq_odds_cache` (et non les snapshots) :
    l'empreinte doit donc inclure cette table, sinon une cote actualisée
    serait servie avec l'ancien verdict.
    """
    parts: list[str] = []
    for name, sql in RECOMMENDATION_FINGERPRINT_QUERIES:
        try:
            row = conn.execute(sql).fetchone()
            values = [str(item) for item in row] if row is not None else ["absent"]
        except sqlite3.Error:
            values = ["indisponible"]
        parts.append(name + "=" + "|".join(values))
    parts.append("engine=" + RECOMMENDATION_ENGINE_SIGNATURE)
    return hashlib.sha1(";".join(parts).encode("utf-8")).hexdigest()[:16]


def ensure_cache_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS matchiq_decision_cache (
          cache_key TEXT PRIMARY KEY,
          payload_json TEXT NOT NULL,
          computed_at TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          duration_ms INTEGER NOT NULL
        )
        """
    )
    conn.commit()


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def compute_upcoming(
    conn: sqlite3.Connection,
    *,
    limit: int = 5,
    competition: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Calcule les décisions sans cache ; aucune écriture hors contexte/version."""
    current = _now(now)
    now_iso = current.isoformat()
    decisions: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    # Un score n'est connu qu'après la fin de la rencontre : on ne peut pas
    # l'utiliser pour une décision prise pendant le match.
    shared_history = [
        dict(row) for row in conn.execute(
            "SELECT * FROM historical_matches WHERE kickoff < ? ORDER BY kickoff DESC",
            ((current - MATCH_WINDOW).isoformat(),),
        )
        if match_end(row["kickoff"]) is not None
        and match_end(row["kickoff"]) <= current
    ]
    if competition:
        rows = conn.execute(
            "SELECT * FROM matches WHERE kickoff > ? AND home_score IS NULL "
            "AND competition LIKE ? ORDER BY kickoff LIMIT ?",
            (now_iso, f"%{competition}%", limit * 4),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM matches WHERE kickoff > ? AND home_score IS NULL "
            "ORDER BY kickoff LIMIT ?",
            (now_iso, limit * 4),
        ).fetchall()
    calibration = validated_models(conn)
    # L'historique est indexé une seule fois par famille : sans cet index,
    # chaque rencontre reparcourait les ~32 000 lignes pour n'en garder que
    # quelques centaines, ce qui dominait le premier calcul des décisions.
    from backend.app.recommendation_service import (
        build_historical_timeline, competition_family, history_before,
    )

    timeline = build_historical_timeline(shared_history)
    for row in rows:
        if len(decisions) >= limit:
            break
        match = dict(row)
        family = competition_family(match.get("competition"))
        # Sous-ensemble strictement équivalent à ce que le moteur sélectionne
        # lui-même (même famille, résultats antérieurs au coup d'envoi).
        family_history = history_before(timeline, family, match.get("kickoff"))
        try:
            prediction = predict(conn, match, history_rows=family_history, as_of=now_iso)
        except InsufficientHistoryError as exc:
            skipped.append({"match_id": match.get("id"), "reason": str(exc)[:180]})
            continue
        except Exception as exc:  # noqa: BLE001 - dégradation tracée
            skipped.append({"match_id": match.get("id"), "reason": type(exc).__name__})
            continue
        decisions.append(build_decision(conn, match, prediction, calibration=calibration))
    return {
        "decisions": decisions,
        "evaluated": len(decisions),
        "skipped": len(skipped),
        "skipped_examples": skipped[:5],
    }


def get_upcoming(
    conn: sqlite3.Connection,
    *,
    limit: int = 5,
    competition: str | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Retourne le cache frais, ou recalcule et le remplace."""
    ensure_cache_table(conn)
    current = _now(now)
    now_iso = current.isoformat()
    fingerprint = data_fingerprint(conn)
    prefix = f"upcoming:{int(limit)}:{(competition or '*').casefold()}"
    key = f"{prefix}:{fingerprint}"
    if not refresh:
        row = conn.execute(
            "SELECT payload_json, computed_at, expires_at, duration_ms "
            "FROM matchiq_decision_cache WHERE cache_key=?", (key,),
        ).fetchone()
        if row is not None:
            try:
                expires = datetime.fromisoformat(str(row[2]).replace("Z", "+00:00"))
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                expires = current
            if expires > current:
                payload = json.loads(row[0])
                payload["cache"] = {
                    "hit": True,
                    "computed_at": row[1],
                    "expires_at": row[2],
                    "duration_ms": int(row[3]),
                    "ttl_seconds": int(ttl_seconds),
                    "fingerprint": fingerprint,
                    "model_signature": MODEL_SIGNATURE,
                }
                return payload

    started = time.perf_counter()
    payload = compute_upcoming(conn, limit=limit, competition=competition, now=current)
    duration_ms = int((time.perf_counter() - started) * 1000)
    expires = current + timedelta(seconds=max(1, int(ttl_seconds)))
    payload["cache"] = {
        "hit": False,
        "computed_at": now_iso,
        "expires_at": expires.isoformat(),
        "duration_ms": duration_ms,
        "ttl_seconds": int(ttl_seconds),
        "fingerprint": fingerprint,
        "model_signature": MODEL_SIGNATURE,
    }
    conn.execute(
        "INSERT OR REPLACE INTO matchiq_decision_cache"
        "(cache_key, payload_json, computed_at, expires_at, duration_ms) VALUES (?,?,?,?,?)",
        (key, json.dumps(payload, ensure_ascii=False, default=str), now_iso,
         expires.isoformat(), duration_ms),
    )
    # Un cache dont la clé a changé (données ou moteur) n'est plus jamais lu :
    # le conserver ne ferait que gonfler la table.
    conn.execute(
        "DELETE FROM matchiq_decision_cache WHERE cache_key LIKE ? AND cache_key <> ?",
        (prefix + ":%", key),
    )
    conn.commit()
    return payload