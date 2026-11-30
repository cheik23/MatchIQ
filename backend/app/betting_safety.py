"""Read and attach cached API-Football prices without network access."""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.recommendation_service import evaluate_prediction, parse_datetime


def read_cached_api_football_odds(db_path, match: dict, *, now=None, max_age_seconds=21600):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    empty = {
        "source": "API-Football", "status": "not_in_cache", "fresh": False,
        "captured_at": None, "match_id": match.get("id"), "fixture_id": None,
        "odds": {}, "markets": {},
        "reason": "Aucune cote correspondante dans le cache local.",
    }
    if match.get("home_score") is not None or match.get("away_score") is not None:
        return {**empty, "status": "not_applicable_completed_match"}
    kickoff = parse_datetime(match.get("kickoff"))
    if kickoff is None or kickoff <= now:
        return {**empty, "status": "not_applicable_started_or_invalid_kickoff"}
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        return {**empty, "status": "cache_unavailable"}
    target_id = str(match.get("id") or "")
    fixture_id = target_id.split(":", 1)[1] if target_id.startswith("api-football:") else ""
    try:
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='matchiq_odds_cache'").fetchone()
            if not table:
                return {**empty, "status": "cache_unavailable"}
            if fixture_id:
                rows = conn.execute(
                    """SELECT fixture_id,match_id,odds_json,captured_at,status
                       FROM matchiq_odds_cache WHERE match_id=? OR fixture_id=?
                       ORDER BY captured_at DESC LIMIT 5""",
                    (target_id, fixture_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT fixture_id,match_id,odds_json,captured_at,status
                       FROM matchiq_odds_cache WHERE match_id=?
                       ORDER BY captured_at DESC LIMIT 5""", (target_id,)
                ).fetchall()
    except sqlite3.Error:
        return {**empty, "status": "cache_unavailable"}
    if not rows:
        return empty
    row = rows[0]
    result = {
        **empty, "match_id": row["match_id"], "fixture_id": str(row["fixture_id"]),
        "captured_at": row["captured_at"], "cache_status": row["status"],
    }
    if str(row["status"] or "unknown") != "ok":
        return {**result, "status": "no_odds", "reason": "Le cache indique qu'aucune cote n'est disponible."}
    try:
        raw = json.loads(row["odds_json"] or "{}")
    except (TypeError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    odds = {}
    allowed = {"match winner", "match result", "1x2"}
    for side in ("home", "draw", "away"):
        item = raw.get(side)
        if isinstance(item, dict):
            raw_odd = item.get("odd")
            bookmaker = item.get("bookmaker")
            market = str(item.get("market") or "Match Winner").strip().casefold()
        else:
            raw_odd, bookmaker, market = item, None, "match winner"
        if market not in allowed:
            continue
        try:
            odd = float(raw_odd)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(odd) and odd > 1:
            odds[side] = {"odd": odd, "bookmaker": bookmaker, "market": "Match Winner"}
    captured = parse_datetime(row["captured_at"])
    base = {**result, "odds": odds, "markets": {
        {"home": "home_win", "draw": "draw", "away": "away_win"}[k]: v
        for k, v in odds.items()
    }}
    if captured is None or captured > now or (now - captured).total_seconds() > max_age_seconds:
        return {**base, "status": "stale", "fresh": False, "reason": "Cote périmée ou horodatage non fiable."}
    if set(odds) != {"home", "draw", "away"}:
        return {**base, "status": "incomplete", "fresh": False, "reason": "Les trois issues 1N2 ne sont pas disponibles."}
    return {
        **base, "status": "fresh", "fresh": True,
        "age_seconds": int((now - captured).total_seconds()),
        "method": "Cotes 1N2 par issue ; les prix peuvent provenir de bookmakers différents.",
    }


def enrich_report_with_api_football_odds(report: dict, match: dict, db_path, *, now=None) -> dict:
    info = read_cached_api_football_odds(db_path, match, now=now)
    report["api_football_odds"] = info
    if not info.get("fresh"):
        return report
    report["real_odds_available"] = True
    report["real_odds_source"] = "API-Football"
    auto = report.get("pre_match_analysis")
    if not isinstance(auto, dict):
        return report
    sides = {"home_win": "home", "draw": "draw", "away_win": "away"}
    for collection in (report.get("markets"), auto.get("markets")):
        if not isinstance(collection, list):
            continue
        for item in collection:
            if not isinstance(item, dict) or item.get("market") not in sides:
                continue
            entry = info["odds"].get(sides[item["market"]])
            if entry:
                item["real_odds"] = entry["odd"]
                item["real_odds_source"] = "API-Football"
                item["odds_bookmaker"] = entry.get("bookmaker")
                item["odds_captured_at"] = info["captured_at"]
    assessment = evaluate_prediction(match, auto, {
        "status": "ok", "source": "API-Football",
        "captured_at": info["captured_at"], "odds": info["odds"],
    })
    auto["real_odds_available"] = True
    auto["real_odds_source"] = "API-Football"
    auto["betting_assessment"] = {
        **assessment,
        "action": "POTENTIAL_VALUE_REQUIRES_REVIEW" if assessment.get("value_bet_permitted") else "NO_VALUE_BET_RECOMMENDATION",
        "message": (
            "Les prix sont frais, mais une value bet est bloquée tant que la calibration hors échantillon n'est pas validée."
            if not assessment.get("value_bet_permitted")
            else "Potentiel soumis à vérification humaine ; aucun gain garanti."
        ),
    }
    report["report_text"] = str(report.get("report_text") or "") + (
        "\n\nCOTES API-FOOTBALL — CACHE LOCAL\n"
        f"Capture UTC : {info['captured_at']}\n"
        f"Domicile : {info['odds']['home']['odd']} ({info['odds']['home'].get('bookmaker') or 'bookmaker inconnu'})\n"
        f"Nul : {info['odds']['draw']['odd']} ({info['odds']['draw'].get('bookmaker') or 'bookmaker inconnu'})\n"
        f"Extérieur : {info['odds']['away']['odd']} ({info['odds']['away'].get('bookmaker') or 'bookmaker inconnu'})\n"
        "Les prix par issue peuvent provenir de bookmakers différents. La présence des cotes ne prouve pas une value bet."
    )
    report["limitations"] = list(report.get("limitations") or []) + [
        "Probabilités du modèle non calibrées : aucune value bet n'est recommandée.",
        "Les cotes API-Football ne sont utilisées que si elles sont complètes, liées au match et âgées de six heures au plus.",
    ]
    return report
