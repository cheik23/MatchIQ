"""Classements courants SportAPI avec cache SQLite persistant."""
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import sqlite3

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(tags=["Classements SportAPI"])

COMPETITIONS = [
    {"id": 9, "name": "Ligue 1", "country": "France"},
    {"id": 24, "name": "Premier League", "country": "Angleterre"},
    {"id": 1, "name": "La Liga", "country": "Espagne"},
    {"id": 2, "name": "Bundesliga", "country": "Allemagne"},
    {"id": 3, "name": "Serie A", "country": "Italie"},
]

BASE_URL = "https://sportapi.ai/api"


def _key():
    path = Path.home() / ".config/matchiq/sportapi_key"
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not value:
        raise RuntimeError("Clé SportAPI absente.")
    return value


def _db(request):
    path = getattr(request.app.state, "db_path", None)
    if not path:
        raise HTTPException(500, "Chemin SQLite indisponible.")
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS matchiq_sportapi_standings (
            competition_id INTEGER PRIMARY KEY,
            competition_name TEXT NOT NULL,
            country TEXT NOT NULL,
            season TEXT,
            payload_json TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            provider_updated_at TEXT
        )
    """)
    return conn


def _find_rows(value, depth=0):
    if depth > 8:
        return None
    if isinstance(value, list):
        if value and all(isinstance(x, dict) for x in value):
            for row in value:
                if any(k in row for k in ("position", "rank", "team", "points")):
                    return value
        for item in value:
            found = _find_rows(item, depth + 1)
            if found is not None:
                return found
    elif isinstance(value, dict):
        preferred = ("standings", "table", "rows", "items", "data", "results")
        for key in preferred:
            if key in value:
                found = _find_rows(value[key], depth + 1)
                if found is not None:
                    return found
        for item in value.values():
            if isinstance(item, (dict, list)):
                found = _find_rows(item, depth + 1)
                if found is not None:
                    return found
    return None


def _normalize(payload):
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise ValueError("Réponse SportAPI invalide ou success=false.")

    rows = _find_rows(payload)
    if not rows:
        raise ValueError("Structure de classement SportAPI non reconnue.")

    result = []
    for index, row in enumerate(rows, 1):
        team = row.get("team") or row.get("participant") or {}
        if isinstance(team, str):
            team_name = team
            logo = None
        elif isinstance(team, dict):
            team_name = team.get("name") or team.get("short_name")
            logo = team.get("logo")
        else:
            team_name, logo = None, None

        team_name = team_name or row.get("team_name") or row.get("name")
        if not team_name:
            raise ValueError("Une ligne du classement ne contient pas de nom d'équipe.")

        def number(*keys):
            for key in keys:
                value = row.get(key)
                if value is not None:
                    try:
                        return int(value)
                    except (ValueError, TypeError):
                        pass
            return 0

        result.append({
            "rank": number("position", "rank") or index,
            "team": str(team_name),
            "logo": logo,
            "played": number("played", "matches_played", "games_played"),
            "wins": number("won", "wins"),
            "draws": number("draw", "draws"),
            "losses": number("lost", "losses"),
            "goals_for": number("goals_for", "goals_scored", "gf"),
            "goals_against": number("goals_against", "goals_conceded", "ga"),
            "goal_difference": number("goal_difference", "goal_diff", "gd"),
            "points": number("points", "pts"),
            "form": row.get("form"),
        })
    return sorted(result, key=lambda x: x["rank"])


def _fetch(competition_id):
    response = httpx.get(
        f"{BASE_URL}/standings/{competition_id}",
        headers={"X-Api-Key": _key(), "Accept": "application/json"},
        timeout=20.0,
    )
    response.raise_for_status()
    return response.json()


def _save(request, comp, payload):
    items = _normalize(payload)
    season = payload.get("season")
    if not season:
        # Cherche aussi une saison dans les enveloppes de réponse.
        def find_season(obj, depth=0):
            if depth > 6 or not isinstance(obj, dict):
                return None
            if obj.get("season"):
                return obj["season"]
            for val in obj.values():
                found = find_season(val, depth + 1) if isinstance(val, dict) else None
                if found:
                    return found
            return None
        season = find_season(payload)

    if not season:
        raise ValueError("La réponse ne contient pas de saison : refus de l'enregistrer.")

    fetched = datetime.now(timezone.utc).isoformat()
    conn = _db(request)
    try:
        conn.execute("""
            INSERT INTO matchiq_sportapi_standings
            (competition_id, competition_name, country, season,
             payload_json, fetched_at, provider_updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(competition_id) DO UPDATE SET
              competition_name=excluded.competition_name,
              country=excluded.country,
              season=excluded.season,
              payload_json=excluded.payload_json,
              fetched_at=excluded.fetched_at,
              provider_updated_at=excluded.provider_updated_at
        """, (
            comp["id"], comp["name"], comp["country"], str(season),
            json.dumps({"items": items}, ensure_ascii=False),
            fetched, payload.get("updated_at"),
        ))
        conn.commit()
    finally:
        conn.close()
    return {
        "competition_id": comp["id"], "competition": comp["name"],
        "country": comp["country"], "season": str(season),
        "fetched_at": fetched, "provider_updated_at": payload.get("updated_at"),
        "source": "SportAPI", "items": items, "stale": False,
    }


def _cached(request, comp):
    conn = _db(request)
    try:
        row = conn.execute(
            "SELECT * FROM matchiq_sportapi_standings WHERE competition_id=?",
            (comp["id"],),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    try:
        items = json.loads(row["payload_json"])["items"]
    except Exception:
        return None

    fetched = row["fetched_at"]
    try:
        age = (datetime.now(timezone.utc) -
               datetime.fromisoformat(fetched)).total_seconds() / 3600
    except Exception:
        age = None
    return {
        "competition_id": comp["id"], "competition": row["competition_name"],
        "country": row["country"], "season": row["season"],
        "fetched_at": fetched, "provider_updated_at": row["provider_updated_at"],
        "source": "SportAPI", "items": items,
        "stale": age is None or age > 24,
        "age_hours": round(age, 1) if age is not None else None,
    }


@router.get("/api/rankings/sportapi/competitions")
def sportapi_competitions():
    return {"items": COMPETITIONS, "source": "SportAPI"}


@router.get("/api/rankings/sportapi/standings")
def sportapi_standings(
    request: Request,
    competition_id: int = Query(..., ge=1),
):
    comp = next((x for x in COMPETITIONS if x["id"] == competition_id), None)
    if not comp:
        raise HTTPException(404, "Compétition SportAPI non configurée.")
    data = _cached(request, comp)
    if not data:
        raise HTTPException(404, "Aucun classement SportAPI en cache. Lance une actualisation.")
    return data


@router.post("/api/rankings/sportapi/refresh")
def sportapi_refresh(
    request: Request,
    competition_id: int = Query(..., ge=1),
):
    comp = next((x for x in COMPETITIONS if x["id"] == competition_id), None)
    if not comp:
        raise HTTPException(404, "Compétition SportAPI non configurée.")
    try:
        payload = _fetch(competition_id)
        return _save(request, comp, payload)
    except Exception as exc:
        cached = _cached(request, comp)
        if cached:
            cached["refresh_error"] = type(exc).__name__
            cached["stale"] = True
            return cached
        raise HTTPException(502, f"SportAPI indisponible ({type(exc).__name__}).")
