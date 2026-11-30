"""Evidence-grounded pre-match analysis reports for MatchIQ.

MATCHIQ_ANALYSIS_REPORT_V1
Only uses local fixture/history/odds data and the project's existing model.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import datetime, timezone, timedelta
from typing import Any


def _norm(value: Any) -> str:
    s = unicodedata.normalize("NFKD", str(value or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def _safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe(v) for v in value]
    if hasattr(value, "item"):
        try:
            return _safe(value.item())
        except Exception:
            pass
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    return str(value)


def _dedupe_history(rows: list[dict], kickoff: datetime | None) -> list[dict]:
    """Filtre l'historique pré-match puis déduplique avec les règles communes."""
    from backend.app.prediction_engine import _historical_row_precedes_target

    eligible = []

    for row in rows:
        if row.get("home_score") is None or row.get("away_score") is None:
            continue

        when = _dt(row.get("kickoff"))
        if when is None or (
            kickoff is not None
            and not _historical_row_precedes_target(
                row.get("kickoff"), kickoff
            )
        ):
            continue

        home, away = _norm(row.get("home_team")), _norm(row.get("away_team"))
        if not home or not away:
            continue

        try:
            int(row["home_score"])
            int(row["away_score"])
        except (TypeError, ValueError, OverflowError):
            continue

        copy = dict(row)
        copy["_parsed_kickoff"] = when
        eligible.append(copy)

    # Utilise les mêmes familles de compétitions, alias et priorités de sources
    # que le moteur de prédiction. Aucune donnée SQLite n'est modifiée.
    from backend.app.prediction_engine import _dedupe_historical_rows

    deduplicated = _dedupe_historical_rows(eligible)
    deduplicated.sort(key=lambda row: row["_parsed_kickoff"], reverse=True)
    return deduplicated


# MATCHIQ_SHARED_HISTORY_DEDUPE_V1

def _team_form(rows: list[dict], team_name: str, sample_size: int = 5) -> dict:
    team = _norm(team_name)
    played = []
    for row in rows:
        home, away = _norm(row.get("home_team")), _norm(row.get("away_team"))
        is_home = home == team
        is_away = away == team
        if not (is_home or is_away):
            continue
        hs, aws = int(row["home_score"]), int(row["away_score"])
        gf, ga = (hs, aws) if is_home else (aws, hs)
        outcome = "W" if gf > ga else "D" if gf == ga else "L"
        opponent = row.get("away_team") if is_home else row.get("home_team")
        played.append({
            "date": row.get("kickoff"),
            "competition": row.get("competition"),
            "opponent": opponent,
            "venue": "home" if is_home else "away",
            "score": f"{hs}-{aws}" if is_home else f"{aws}-{hs}",
            "goals_for": gf,
            "goals_against": ga,
            "result": outcome,
        })
        if len(played) >= sample_size:
            break
    count = len(played)
    wins = sum(x["result"] == "W" for x in played)
    draws = sum(x["result"] == "D" for x in played)
    losses = sum(x["result"] == "L" for x in played)
    scored = sum(x["goals_for"] for x in played)
    conceded = sum(x["goals_against"] for x in played)
    return {
        "team": team_name,
        "sample_size": count,
        "form": "-".join(x["result"] for x in played) or None,
        "record": {"wins": wins, "draws": draws, "losses": losses},
        "goals_scored": scored,
        "goals_conceded": conceded,
        "avg_goals_scored": round(scored / count, 2) if count else None,
        "avg_goals_conceded": round(conceded / count, 2) if count else None,
        "recent_matches": [{k: v for k, v in x.items()} for x in played],
        "note": None if count >= sample_size else f"Seulement {count} résultat(s) historique(s) disponible(s) sur {sample_size} recherchés.",
    }


def _find_number(value: Any, aliases: set[str]) -> float | None:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).casefold())
            if normalized in aliases and isinstance(child, (int, float)) and not isinstance(child, bool):
                number = float(child)
                if math.isfinite(number):
                    return number
        for child in value.values():
            found = _find_number(child, aliases)
            if found is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for child in value:
            found = _find_number(child, aliases)
            if found is not None:
                return found
    return None


def _probability(value: float | None) -> float | None:
    if value is None or value < 0:
        return None
    if 1 < value <= 100:
        value /= 100.0
    if value > 1:
        return None
    return round(value, 6)


def _model_summary(raw: Any) -> dict:
    home = _probability(_find_number(raw, {
        "homewinprobability", "homewinprob", "homeprobability", "probhomewin",
        "probhome", "phome", "homewin", "homeprob", "home",
    }))
    draw = _probability(_find_number(raw, {
        "drawprobability", "drawprob", "probdraw", "pdraw", "draw",
    }))
    away = _probability(_find_number(raw, {
        "awaywinprobability", "awaywinprob", "awayprobability", "probawaywin",
        "probaway", "paway", "awaywin", "awayprob", "away",
    }))
    probs = {"home": home, "draw": draw, "away": away} if all(x is not None for x in (home, draw, away)) else None
    if probs:
        total = sum(probs.values())
        if total <= 0 or abs(total - 1.0) > 0.08:
            probs = None
        else:
            probs = {k: round(v / total, 6) for k, v in probs.items()}

    home_goals = _find_number(raw, {
        "expectedhomegoals", "expectedgoalshome", "homeexpectedgoals", "predictedhomegoals",
        "homegoalsexpected", "homexg", "lambdahome",
    })
    away_goals = _find_number(raw, {
        "expectedawaygoals", "expectedgoalsaway", "awayexpectedgoals", "predictedawaygoals",
        "awaygoalsexpected", "awayxg", "lambdaaway",
    })
    score = None
    if home_goals is not None and away_goals is not None:
        score = {"home": round(home_goals, 2), "away": round(away_goals, 2)}
    return {"probabilities_1x2": probs, "expected_goals": score, "raw_output": _safe(raw)}


def _read_odds(odds_row: dict | None, now: datetime, kickoff: datetime | None) -> dict:
    empty = {"status": "unavailable", "fresh": False, "captured_at": None, "markets": {}}
    if not odds_row:
        return empty
    captured = _dt(odds_row.get("captured_at"))
    status = str(odds_row.get("status") or "unknown")
    try:
        raw = json.loads(odds_row.get("odds_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        raw = {}
    fresh = bool(
        status == "ok" and captured is not None
        and timedelta(0) <= now - captured <= timedelta(hours=6)
        and kickoff is not None and kickoff > now
        and isinstance(raw, dict) and raw
    )
    markets = {}
    if isinstance(raw, dict):
        for outcome in ("home", "draw", "away"):
            entry = raw.get(outcome)
            if isinstance(entry, dict):
                try:
                    odd = float(entry.get("odd"))
                except (TypeError, ValueError):
                    continue
                if odd > 1:
                    markets[outcome] = {
                        "odd": odd,
                        "bookmaker": entry.get("bookmaker"),
                        "market": entry.get("market", "Match Winner"),
                    }
            elif isinstance(entry, (int, float)) and float(entry) > 1:
                markets[outcome] = {"odd": float(entry), "bookmaker": None, "market": "Match Winner"}
    return {
        "status": status,
        "fresh": fresh,
        "captured_at": captured.isoformat() if captured else odds_row.get("captured_at"),
        "markets": markets,
        "note": None if fresh else "Cotes absentes, périmées, ou match déjà commencé : aucune recommandation de mise ne sera validée.",
    }


def _build_match_analysis_unchecked(
    match: dict,
    historical_rows: list[dict],
    odds_row: dict | None = None,
    *,
    now: datetime | None = None,
    prediction_builder=None,
) -> dict:
    """Build a transparent report from local data; never fabricates missing facts."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    match = dict(match)
    kickoff = _dt(match.get("kickoff"))
    history = _dedupe_history([dict(r) for r in historical_rows], kickoff)
    home_team, away_team = match.get("home_team"), match.get("away_team")
    home_form = _team_form(history, home_team or "", 5)
    away_form = _team_form(history, away_team or "", 5)
    head_to_head = []
    home_key, away_key = _norm(home_team), _norm(away_team)
    for row in history:
        rh, ra = _norm(row.get("home_team")), _norm(row.get("away_team"))
        if (rh == home_key and ra == away_key) or (rh == away_key and ra == home_key):
            hs, aws = int(row["home_score"]), int(row["away_score"])
            head_to_head.append({
                "date": row.get("kickoff"),
                "competition": row.get("competition"),
                "home_team": row.get("home_team"),
                "away_team": row.get("away_team"),
                "score": f"{hs}-{aws}",
            })
            if len(head_to_head) == 5:
                break

    error = None
    model_raw = None
    model_status = "not_run"
    try:
        if prediction_builder is None:
            from backend.app.prediction_engine import build_pre_match_prediction, InsufficientHistoryError
            prediction_builder = build_pre_match_prediction
        else:
            InsufficientHistoryError = type("InsufficientHistoryError", (Exception,), {})
        model_raw = prediction_builder(match, history)
        model_status = "ok"
    except Exception as exc:
        # Don't leak internals or environment secrets to API clients.
        if type(exc).__name__ == "InsufficientHistoryError":
            model_status = "insufficient_history"
            error = "L'historique disponible ne suffit pas au moteur pour calculer une prédiction."
        else:
            model_status = "error"
            error = f"Le moteur n'a pas pu calculer cette rencontre ({type(exc).__name__})."

    model = _model_summary(model_raw)
    odds = _read_odds(odds_row, now, kickoff)
    probabilities = model.get("probabilities_1x2")
    ev = {}
    if odds["fresh"] and probabilities:
        for outcome, entry in odds["markets"].items():
            probability = probabilities.get(outcome)
            if probability is not None:
                ev[outcome] = round((probability * entry["odd"] - 1) * 100, 2)
    value_outcome = max(ev, key=ev.get) if ev else None
    value_percent = ev.get(value_outcome) if value_outcome else None

    if model_status != "ok":
        verdict = "ANALYSE INCOMPLÈTE — historique ou modèle insuffisant"
        value_status = "not_evaluable"
    elif not probabilities:
        verdict = "PRÉDICTION DISPONIBLE, PROBABILITÉS 1X2 NON EXPOSÉES PAR LE MOTEUR"
        value_status = "not_evaluable"
    elif not odds["fresh"]:
        verdict = "PRÉDICTION EXPLORATOIRE — aucune cote fraîche pour comparer"
        value_status = "no_fresh_odds"
    elif value_percent is not None and value_percent >= 3:
        verdict = "POTENTIEL STATISTIQUE À VÉRIFIER — modèle non calibré"
        value_status = "potential_value_unvalidated"
    else:
        verdict = "AUCUN AVANTAGE ESTIMÉ AU SEUIL DE 3 %"
        value_status = "no_value_at_threshold"

    return _safe({
        "match": {
            "id": match.get("id"),
            "competition": match.get("competition"),
            "kickoff": kickoff.isoformat() if kickoff else match.get("kickoff"),
            "home_team": home_team,
            "away_team": away_team,
        },
        "historical_basis": {
            "deduplicated_results_before_kickoff": len(history),
            "home_team_matches_in_form_sample": home_form["sample_size"],
            "away_team_matches_in_form_sample": away_form["sample_size"],
            "historical_data_is_not_guaranteed_complete": True,
        },
        "recent_form": {"home": home_form, "away": away_form},
        "head_to_head_last_five": head_to_head,
        "model": {
            "status": model_status,
            "error": error,
            "probabilities_1x2": model.get("probabilities_1x2"),
            "expected_goals": model.get("expected_goals"),
            "raw_output": model.get("raw_output"),
            "calibrated": False,
        },
        "odds": odds,
        "expected_return_percent_by_outcome": ev,
        "best_estimated_outcome": value_outcome,
        "best_estimated_return_percent": value_percent,
        "value_status": value_status,
        "verdict": verdict,
        "limitations": [
            "Les probabilités sont exploratoires et ne sont pas réputées calibrées.",
            "La forme et les confrontations dépendent des résultats présents dans la base locale.",
            "Un rendement estimé positif ne garantit pas de gain.",
        ],
    })



def build_match_analysis(
    match: dict,
    historical_rows: list[dict],
    odds_row: dict | None = None,
    *,
    now: datetime | None = None,
    prediction_builder=None,
) -> dict:
    """Fail-closed wrapper: hides actionable value claims until calibration is validated."""
    report = _build_match_analysis_unchecked(
        match, historical_rows, odds_row, now=now, prediction_builder=prediction_builder
    )
    from backend.app.recommendation_service import has_validated_calibration

    model = report.get("model") if isinstance(report.get("model"), dict) else {}
    gate_input = {
        "model": model,
        "model_calibrated": model.get("calibrated") is True,
        "calibration": report.get("calibration") or model.get("calibration"),
    }
    calibrated = has_validated_calibration(gate_input)
    report["model_calibration_validated"] = calibrated
    report["value_bet_permitted"] = False
    status = str(report.get("value_status") or "").casefold()
    if not calibrated and status in {
        "potential_value_unvalidated", "value_potential", "value_confirmed"
    }:
        report["exploratory_best_estimated_outcome"] = report.get("best_estimated_outcome")
        report["exploratory_expected_return_percent"] = report.get("best_estimated_return_percent")
        report["best_estimated_outcome"] = None
        report["best_estimated_return_percent"] = None
        report["value_status"] = "model_uncalibrated_no_value_call"
        report["verdict"] = (
            "Aucune recommandation de pari : la calibration chronologique hors "
            "échantillon n'est pas validée. Le rendement calculé reste exploratoire."
        )
    elif calibrated and status == "potential_value_unvalidated":
        try:
            ev = float(report.get("best_estimated_return_percent"))
        except (TypeError, ValueError, OverflowError):
            ev = None
        odds_info = report.get("odds")
        if isinstance(odds_info, dict) and odds_info.get("fresh") and ev is not None and ev >= 3:
            report["value_status"] = "value_potential"
            report["value_bet_permitted"] = True
    return report
