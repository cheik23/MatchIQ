"""Classements officiels déjà enregistrés en SQLite.

Les scripts d'actualisation stockent la réponse brute du fournisseur dans
`matchiq_official_standings`. Ces classements étaient mesurés mais jamais
exposés par l'API : cette route les lit sans aucun appel réseau, avec leur
source et leur date d'observation. Un classement périmé reste affiché comme
périmé.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(tags=["Classements officiels"])

STALE_AFTER_HOURS = 24


def _age_hours(fetched_at: Any) -> float | None:
    try:
        moment = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - moment).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def _table_entries(payload: Any) -> list[dict[str, Any]]:
    """Extrait les lignes d'un payload API-Football ou d'un cache déjà aplati."""
    if not isinstance(payload, dict):
        return []
    flat = payload.get("items")
    if isinstance(flat, list):
        return [row for row in flat if isinstance(row, dict)]
    groups = payload.get("standings")
    if isinstance(groups, list) and groups:
        first = groups[0]
        table = first.get("table") if isinstance(first, dict) else None
        if isinstance(table, list):
            return [row for row in table if isinstance(row, dict)]
        # Certains caches stockent directement la liste des lignes.
        return [row for row in groups if isinstance(row, dict)]
    return []


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _normalise(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Accepte le format API-Football (`all.goals`) et football-data.org (`playedGames`)."""
    # Cache aplati (déjà normalisé) : on le rend tel quel.
    if isinstance(entry.get("team"), str):
        return entry
    team_block = entry.get("team") if isinstance(entry.get("team"), dict) else {}
    team = team_block.get("name") or team_block.get("shortName")
    if not team:
        return None
    overall = entry.get("all") if isinstance(entry.get("all"), dict) else {}
    goals = overall.get("goals") if isinstance(overall.get("goals"), dict) else {}
    played = _first(overall.get("played"), entry.get("playedGames"), entry.get("played"))
    won = _first(overall.get("win"), entry.get("won"), entry.get("wins"))
    drawn = _first(overall.get("draw"), entry.get("draw"), entry.get("draws"))
    lost = _first(overall.get("lose"), entry.get("lost"), entry.get("losses"))
    goals_for = _first(goals.get("for"), entry.get("goalsFor"), entry.get("goals_for"))
    goals_against = _first(goals.get("against"), entry.get("goalsAgainst"), entry.get("goals_against"))
    difference = _first(entry.get("goalsDiff"), entry.get("goalDifference"), entry.get("goal_difference"))
    if difference is None and goals_for is not None and goals_against is not None:
        difference = goals_for - goals_against
    return {
        "rank": _first(entry.get("rank"), entry.get("position")),
        "team": team,
        "played": played,
        "wins": won,
        "draws": drawn,
        "losses": lost,
        "goals_for": goals_for,
        "goals_against": goals_against,
        "goal_difference": difference,
        "points": entry.get("points"),
        "form": entry.get("form"),
    }


def read_standings(conn: sqlite3.Connection, competition: str | None = None) -> dict[str, Any]:
    try:
        rows = conn.execute(
            "SELECT competition_name, season, payload_json, fetched_at "
            "FROM matchiq_official_standings ORDER BY competition_name"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    catalog: list[dict[str, Any]] = []
    selected: dict[str, Any] | None = None
    for row in rows:
        name = str(row[0])
        try:
            entries = _table_entries(json.loads(row[2] or "{}"))
        except ValueError:
            entries = []
        age = _age_hours(row[3])
        stale = age is None or age > STALE_AFTER_HOURS
        catalog.append({
            "competition": name,
            "season": row[1],
            "fetched_at": row[3],
            "teams": len(entries),
            "age_hours": round(age, 1) if age is not None else None,
            "stale": stale,
        })
        if selected is None and competition and name.casefold() == competition.casefold():
            items = [item for item in (_normalise(entry) for entry in entries) if item]
            selected = {
                "source": "API-Football",
                "competition": name,
                "season": row[1],
                "fetched_at": row[3],
                "age_hours": round(age, 1) if age is not None else None,
                "stale": stale,
                "items": items,
                "note": (
                    "Classement officiel du fournisseur, enregistré localement. "
                    "Il n'est ni recalculé ni complété par MatchIQ."
                ),
            }
    if selected is not None:
        selected["competitions"] = catalog
        return selected
    if competition:
        available = [item["competition"] for item in catalog]
        raise HTTPException(
            status_code=404,
            detail={
                "message": "Aucun classement officiel enregistré pour cette compétition.",
                "available": available,
            },
        )
    return {
        "source": "API-Football",
        "competitions": catalog,
        "items": [],
        "note": "Aucune compétition demandée : catalogue des classements enregistrés.",
    }


@router.get("/api/rankings/official-standings")
def official_standings(
    request: Request,
    competition: str | None = Query(default=None, max_length=120),
):
    path = getattr(request.app.state, "db_path", None)
    if not path:
        raise HTTPException(500, "Chemin SQLite indisponible.")
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        return read_standings(conn, competition)
    finally:
        conn.close()
