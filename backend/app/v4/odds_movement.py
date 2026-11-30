"""Mouvement des cotes et Closing Line Value, sans inventer de clôture.

Un snapshot n'est une « clôture » que si son horodatage est antérieur au coup
d'envoi. Avant le match, le dernier prix est un prix courant, pas une clôture.
"""
from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

# Une cote n'est une clôture que si elle a été observée peu avant le coup
# d'envoi. Un dernier prix vieux de six heures est un prix précoce, pas une
# clôture : le présenter comme telle fabriquerait un CLV artificiel.
CLOSING_MAX_AGE_MINUTES = 90

# Les fournisseurs nomment différemment le même marché. Sans normalisation,
# « 1x2 » et « Match Winner » forment deux séries distinctes pour le même
# bookmaker : le mouvement est éclaté et la clôture peut être manquée.
_MARKET_ALIASES = {
    "1x2": "1x2",
    "1 x 2": "1x2",
    "match winner": "1x2",
    "match result": "1x2",
    "full time result": "1x2",
    "winner": "1x2",
    "double chance": "double_chance",
    "dc": "double_chance",
    "over under": "over_under",
    "over/under": "over_under",
    "totals": "over_under",
    "total goals": "over_under",
    "btts": "btts",
    "both teams to score": "btts",
}


def market_key(label: Any) -> str:
    """Clé canonique d'un marché, sans modifier le libellé brut stocké."""
    cleaned = re.sub(r"[^a-z0-9/]+", " ", str(label or "").lower()).strip()
    return _MARKET_ALIASES.get(cleaned, cleaned.replace(" ", "_"))


def _parse(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _odd(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 1.0 else None


def _direction(opening: float, latest: float) -> str:
    if abs(latest - opening) < 1e-9:
        return "stable"
    return "shortening" if latest < opening else "drifting"


def movement_for_match(
    conn: sqlite3.Connection,
    match_id: str,
    *,
    market: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Historique par bookmaker et issue, avec clôture seulement si prouvée."""
    now = now or datetime.now(timezone.utc)
    match = conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff FROM matches WHERE id=?",
        (match_id,),
    ).fetchone()
    if match is None:
        return {
            "match_id": match_id,
            "status": "not_found",
            "movements": [],
            "best_current": {},
            "note": "Rencontre absente de la table matches.",
        }
    kickoff = _parse(match["kickoff"])
    rows = conn.execute(
        "SELECT bookmaker, market, line, selection, odd, captured_at, kind "
        "FROM matchiq_odds_snapshots WHERE match_id=?"
        " ORDER BY captured_at ASC, id ASC",
        (match_id,),
    ).fetchall()
    wanted = market_key(market) if market else None
    groups: dict[tuple[str, str, str, str], list[Any]] = defaultdict(list)
    raw_labels: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    for row in rows:
        odd = _odd(row["odd"])
        if odd is None:
            continue
        key = market_key(row["market"])
        if wanted is not None and key != wanted:
            continue
        group_key = (str(row["bookmaker"]), key,
                     str(row["line"] or ""), str(row["selection"]))
        groups[group_key].append(row)
        raw_labels[group_key].add(str(row["market"]))

    movements: list[dict[str, Any]] = []
    current_by_selection: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for (bookmaker, group_market, line, selection), items in sorted(groups.items()):
        opening_row = items[0]
        latest_row = items[-1]
        opening = _odd(opening_row["odd"])
        latest = _odd(latest_row["odd"])
        if opening is None or latest is None:
            continue
        closing_row = None
        last_prekickoff_row = None
        minutes_before_kickoff = None
        closing_quality = "no_pre_kickoff_snapshot"
        if kickoff is not None and now > kickoff:
            before = [item for item in items if (_parse(item["captured_at"]) or now) <= kickoff]
            last_prekickoff_row = before[-1] if before else None
            if last_prekickoff_row is not None:
                observed = _parse(last_prekickoff_row["captured_at"])
                if observed is not None:
                    minutes_before_kickoff = round(
                        (kickoff - observed).total_seconds() / 60.0, 1
                    )
                    if 0 <= minutes_before_kickoff <= CLOSING_MAX_AGE_MINUTES:
                        closing_row = last_prekickoff_row
                        closing_quality = "confirmed"
                    else:
                        closing_quality = "too_far_from_kickoff"
        closing = _odd(closing_row["odd"]) if closing_row else None
        phases = []
        for index, observation in enumerate(items):
            if index == 0:
                phase = "opening"
            elif closing_row is not None and observation is closing_row:
                phase = "closing"
            elif index == len(items) - 1 and closing_row is None:
                phase = "current"
            else:
                phase = "intermediate"
            phases.append({
                "phase": phase,
                "odd": _odd(observation["odd"]),
                "captured_at": observation["captured_at"],
            })
        item = {
            "bookmaker": bookmaker,
            "market": group_market,
            "market_raw": sorted(raw_labels[(bookmaker, group_market, line, selection)]),
            "line": line or None,
            "selection": selection,
            "opening_odd": opening,
            "opening_at": opening_row["captured_at"],
            "latest_odd": latest,
            "latest_at": latest_row["captured_at"],
            "closing_odd": closing,
            "closing_at": closing_row["captured_at"] if closing_row else None,
            "closing_quality": closing_quality,
            "closing_rule_minutes": CLOSING_MAX_AGE_MINUTES,
            "minutes_before_kickoff": minutes_before_kickoff,
            "last_prekickoff_odd": (
                _odd(last_prekickoff_row["odd"]) if last_prekickoff_row else None
            ),
            "last_prekickoff_at": (
                last_prekickoff_row["captured_at"] if last_prekickoff_row else None
            ),
            "closing_source": (
                "confirmed_pre_kickoff_snapshot" if closing
                else ("too_far_from_kickoff" if last_prekickoff_row else "not_available")
            ),
            "delta": round(latest - opening, 4),
            "delta_percent": round((latest / opening - 1.0) * 100, 3) if opening else None,
            "implied_delta": round(1.0 / latest - 1.0 / opening, 6),
            "direction": _direction(opening, latest),
            "observations": len(items),
            "phases": phases,
            "kind": latest_row["kind"],
        }
        movements.append(item)
        current_by_selection[selection].append(item)

    best_current = {}
    for selection, items in current_by_selection.items():
        best = max(items, key=lambda item: item["latest_odd"])
        best_current[selection] = {
            "bookmaker": best["bookmaker"],
            "market": best["market"],
            "line": best["line"],
            "odd": best["latest_odd"],
            "captured_at": best["latest_at"],
            "closing_odd": best["closing_odd"],
        }

    directions = {key: 0 for key in ("shortening", "drifting", "stable")}
    for item in movements:
        directions[item["direction"]] += 1
    return {
        "match_id": match_id,
        "match": dict(match),
        "status": "ok" if movements else "no_snapshots",
        "snapshots": sum(len(items) for items in groups.values()),
        "movements": movements,
        "best_current": best_current,
        "direction_counts": directions,
        "closing_available": sum(1 for item in movements if item["closing_odd"] is not None),
        "closing_quality_counts": {
            quality: sum(1 for item in movements if item["closing_quality"] == quality)
            for quality in ("confirmed", "too_far_from_kickoff", "no_pre_kickoff_snapshot")
        },
        "closing_rule": {
            "max_age_minutes": CLOSING_MAX_AGE_MINUTES,
            "description": (
                "Une clôture est confirmée si le dernier snapshot avant le coup d'envoi "
                f"a été observé au plus {CLOSING_MAX_AGE_MINUTES} minutes avant celui-ci."
            ),
        },
        "generated_at": now.isoformat(),
        "note": (
            "La clôture n'est exposée que si un snapshot précède réellement le coup d'envoi "
            f"et reste proche de celui-ci (≤ {CLOSING_MAX_AGE_MINUTES} min). "
            "Le dernier prix d'un match non commencé, ou un prix trop ancien, n'est pas une clôture."
        ),
    }


def calculate_clv(taken_odd: float, closing_odd: float) -> dict[str, Any]:
    """CLV prix : positif si la cote prise est supérieure à la clôture."""
    taken = _odd(taken_odd)
    closing = _odd(closing_odd)
    if taken is None or closing is None:
        return {
            "taken_odd": taken,
            "closing_odd": closing,
            "clv_percent": None,
            "beat_closing": None,
            "reason": "cote_invalide",
        }
    return {
        "taken_odd": taken,
        "closing_odd": closing,
        "clv_percent": round((taken / closing - 1.0) * 100, 3),
        "implied_probability_taken": round(1.0 / taken, 6),
        "implied_probability_closing": round(1.0 / closing, 6),
        "beat_closing": taken > closing,
        "reason": None,
    }


def clv_for_selection(
    conn: sqlite3.Connection,
    match_id: str,
    selection: str,
    taken_odd: float,
    *,
    market: str | None = "1x2",
    now: datetime | None = None,
) -> dict[str, Any]:
    movement = movement_for_match(conn, match_id, market=market, now=now)
    candidates = [
        item for item in movement["movements"]
        if item["selection"] == selection and item["closing_odd"] is not None
    ]
    if not candidates:
        same_selection = [
            item for item in movement["movements"] if item["selection"] == selection
        ]
        return {
            "match_id": match_id,
            "selection": selection,
            "status": "closing_unavailable",
            "taken_odd": taken_odd,
            "clv": None,
            "closing_rule": movement.get("closing_rule"),
            "observed_closing_candidates": [
                {
                    "bookmaker": item["bookmaker"],
                    "closing_quality": item["closing_quality"],
                    "last_prekickoff_odd": item["last_prekickoff_odd"],
                    "minutes_before_kickoff": item["minutes_before_kickoff"],
                }
                for item in same_selection
            ],
            "note": (
                "Aucune cote de clôture prouvée : aucun CLV calculé. Un dernier prix "
                "trop éloigné du coup d'envoi est signalé, jamais utilisé comme clôture."
            ),
        }
    closing = max(candidates, key=lambda item: item["latest_at"])
    return {
        "match_id": match_id,
        "selection": selection,
        "status": "ok",
        "bookmaker": closing["bookmaker"],
        "closing_at": closing["closing_at"],
        "closing_quality": closing["closing_quality"],
        "minutes_before_kickoff": closing["minutes_before_kickoff"],
        "closing_rule": movement.get("closing_rule"),
        "clv": calculate_clv(taken_odd, closing["closing_odd"]),
    }