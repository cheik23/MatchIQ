"""Touchline Wire : Premier League uniquement, compositions PRÉDITES.

Règle absolue : `is_predicted=1`, `is_official=0`, confiance du fournisseur
conservée telle quelle. Une composition prédite n'est jamais convertie en
composition officielle et n'entre pas dans le modèle principal.
"""
from __future__ import annotations

from typing import Any

from backend.app.sources import store

SOURCE_ID = "touchlinewire"
BASE_URL = "https://touchlinewire.com"
ATTRIBUTION = "Data by Touchline Wire (https://touchlinewire.com)"


def parse_table_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "team_external": str(row.get("team_id") or row.get("short_name") or row.get("name") or ""),
        "team_name": row.get("name"),
        "rank": row.get("rank"),
        "played": row.get("played"),
        "won": row.get("won"),
        "drawn": row.get("drawn"),
        "lost": row.get("lost"),
        "goals_for": row.get("goals_for"),
        "goals_against": row.get("goals_against"),
        "points": row.get("points"),
        "form": row.get("form"),
    }


def parse_lineup(club: dict[str, Any]) -> tuple[str, str | None, list[dict[str, Any]]]:
    slug = str(club.get("slug") or club.get("club") or "").lower()
    formation = club.get("formation")
    confidence = club.get("tactical_confidence_rate")
    players = []
    for starter in club.get("starters") or []:
        players.append({
            "player_external": starter.get("id"),
            "player_name": starter.get("name") or starter.get("web_name"),
            "position": starter.get("position"),
            "is_starter": 1,
            "confidence": confidence,
            "status": "predicted_starter",
        })
    for bench in club.get("bench") or []:
        players.append({
            "player_external": bench.get("id"),
            "player_name": bench.get("name") or bench.get("web_name"),
            "position": bench.get("position"),
            "is_starter": 0,
            "confidence": confidence,
            "status": "predicted_bench",
        })
    return slug, formation, [p for p in players if p["player_external"] is not None]


def parse_injury(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "player_external": row.get("player_id"),
        "player_name": row.get("display_name") or row.get("name") or row.get("web_name"),
        "club_external": str(row.get("team_id") or row.get("team") or ""),
        "status": row.get("status"),
        "chance_of_playing": row.get("chance_of_playing"),
        "category": row.get("category"),
        "expected_return": row.get("expected_return"),
        "news": row.get("news"),
        "published_at": row.get("last_verified_iso"),
    }


def collect(conn, client, *, dry_run: bool = False) -> dict[str, Any]:
    stats = {"source": SOURCE_ID, "standings": 0, "clubs": 0, "predicted_players": 0,
             "availability": 0, "attribution": ATTRIBUTION}
    with store.run(conn, SOURCE_ID, "/api/v1/table", dry_run=dry_run) as run_info:
        payload, meta = client.get_json("/api/v1/table", cache_ttl=600, allow_network=not dry_run)
        run_info["requests"] = 0 if meta.get("cached") else 1
        body = payload or {}
        season = str(((body.get("meta") or {}).get("season")) or "")
        competition = str(((body.get("meta") or {}).get("competition")) or "premier-league")
        rows = [parse_table_row(r) for r in body.get("data") or [] if r.get("name")]
        written = store.upsert_standings(conn, SOURCE_ID, competition, season, rows)
        run_info["rows"] = written
        stats["standings"] = written

    with store.run(conn, SOURCE_ID, "/api/v1/lineups", dry_run=dry_run) as run_info:
        payload, meta = client.get_json("/api/v1/lineups", cache_ttl=600, allow_network=not dry_run)
        run_info["requests"] = 0 if meta.get("cached") else 1
        data = (payload or {}).get("data") or []
        written = 0
        for club in data:
            slug, formation, players = parse_lineup(club)
            if not slug or not players:
                continue
            written += store.upsert_lineups(
                conn, SOURCE_ID, slug, None, formation, players,
                is_predicted=True, published_at=(payload or {}).get("meta", {}).get("timestamp_iso"))
            stats["clubs"] += 1
        run_info["rows"] = written
        stats["predicted_players"] = written

    with store.run(conn, SOURCE_ID, "/api/v1/injuries", dry_run=dry_run) as run_info:
        payload, meta = client.get_json("/api/v1/injuries", cache_ttl=600, allow_network=not dry_run)
        run_info["requests"] = 0 if meta.get("cached") else 1
        rows = [parse_injury(r) for r in (payload or {}).get("data") or []]
        rows = [r for r in rows if r["player_external"] is not None]
        written = store.upsert_availability(conn, SOURCE_ID, rows)
        run_info["rows"] = written
        stats["availability"] = written
    return stats
