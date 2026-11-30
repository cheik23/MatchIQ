"""OpenLigaDB : calendriers, résultats, mi-temps et buts (Allemagne/Autriche).

Licence ODbL 1.0. L'API documente 60 requêtes/minute ; l'adaptateur n'appelle
qu'un endpoint par ligue et par saison, avec un intervalle minimal configuré.
Aucune donnée n'est inventée : un champ absent reste NULL.
"""
from __future__ import annotations

from typing import Any

from backend.app.sources import store

SOURCE_ID = "openligadb"
BASE_URL = "https://api.openligadb.de"
ATTRIBUTION = "Données OpenLigaDB (ODbL)"


def _final_score(item: dict[str, Any]) -> tuple[int | None, int | None]:
    results = item.get("matchResults") or []
    final = next((r for r in results if r.get("resultTypeID") == 2), None)
    if final is None:
        return None, None
    return final.get("pointsTeam1"), final.get("pointsTeam2")


def _half_score(item: dict[str, Any]) -> tuple[int | None, int | None]:
    results = item.get("matchResults") or []
    half = next((r for r in results if r.get("resultTypeID") == 1), None)
    if half is None:
        return None, None
    return half.get("pointsTeam1"), half.get("pointsTeam2")


def parse_match(item: dict[str, Any]) -> dict[str, Any]:
    home_goals, away_goals = _final_score(item)
    home_ht, away_ht = _half_score(item)
    finished = bool(item.get("matchIsFinished"))
    kickoff = item.get("matchDateTimeUTC") or item.get("matchDateTime")
    return {
        "external_id": str(item["matchID"]),
        "competition_external": str(item.get("leagueShortcut") or ""),
        "competition": item.get("leagueName"),
        "country": "DE" if str(item.get("leagueShortcut", "")).startswith("bl") else None,
        "season": str(item.get("leagueSeason") or ""),
        "kickoff_utc": kickoff,
        "home_team": (item.get("team1") or {}).get("teamName"),
        "away_team": (item.get("team2") or {}).get("teamName"),
        "home_goals": home_goals if finished else None,
        "away_goals": away_goals if finished else None,
        "home_ht": home_ht,
        "away_ht": away_ht,
        "status": "finished" if finished else "scheduled",
        "venue": None,
        "referee": None,
        "published_at": item.get("lastUpdateDateTime"),
        "data_status": "available" if finished else "not_available",
    }


def parse_events(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Buts uniquement (l'API ne publie pas les cartons ni les compositions)."""
    events = []
    for goal in item.get("goals") or []:
        team_id = goal.get("scoreTeam1") is not None and (goal.get("scoreTeam1") or 0) > 0
        events.append({
            "minute": goal.get("matchMinute"),
            "event_type": "own_goal" if goal.get("isOwnGoal") else (
                "penalty" if goal.get("isPenalty") else "goal"),
            "team": "home" if goal.get("scoreTeam1") is not None and
                    (goal.get("scoreTeam1") or 0) > 0 and not goal.get("isOwnGoal") else None,
            "player": goal.get("goalGetterName"),
            "assist": None,
            "detail": goal.get("comment"),
        })
    return events


def collect(conn, client, *, leagues: tuple[str, ...] = ("bl1", "bl2"),
            seasons: tuple[int, ...] = (2026,), limit: int | None = None,
            dry_run: bool = False) -> dict[str, Any]:
    stats = {"source": SOURCE_ID, "endpoints": 0, "matches": 0, "finished": 0,
             "events": 0, "leagues": [], "errors": []}
    for league in leagues:
        for season in seasons:
            path = f"/getmatchdata/{league}/{season}"
            with store.run(conn, SOURCE_ID, path, dry_run=dry_run) as run_info:
                try:
                    payload, meta = client.get_json(path, cache_ttl=600,
                                                    allow_network=not dry_run)
                except store.SourceError as exc:
                    stats["errors"].append(f"{league}/{season}: {exc}")
                    raise
                run_info["requests"] = 0 if meta.get("cached") else 1
                items = payload if isinstance(payload, list) else []
                if limit:
                    items = items[:limit]
                written = 0
                for item in items:
                    if not item.get("matchID"):
                        continue
                    store.upsert_match(conn, SOURCE_ID, parse_match(item), commit=False)
                    events = parse_events(item)
                    if events:
                        store.replace_events(conn, SOURCE_ID, str(item["matchID"]), events)
                        stats["events"] += len(events)
                    written += 1
                    if item.get("matchIsFinished"):
                        stats["finished"] += 1
                conn.commit()
                run_info["rows"] = written
                stats["matches"] += written
                stats["endpoints"] += 1
                stats["leagues"].append({"league": league, "season": season, "matches": written})
    return stats
