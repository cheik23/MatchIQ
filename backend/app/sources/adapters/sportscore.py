"""SportScore : scores en direct, détails de match, classements, buteurs.

API sans clé, ~10 000 requêtes/24 h/IP, attribution visible obligatoire
(« Powered by SportScore » + lien dofollow). Les identifiants de match exposés
par l'API de liste sont les slugs d'URL ; on les utilise tels quels.
"""
from __future__ import annotations

import re
from typing import Any

from backend.app.sources import store

SOURCE_ID = "sportscore"
BASE_URL = "https://sportscore.com"
ATTRIBUTION = "Powered by SportScore (https://sportscore.com)"
SRC = "matchiq-local"


def _slug_from_url(url: str | None) -> str | None:
    if not url:
        return None
    match = re.search(r"/football/match/([^/]+)/", url)
    return match.group(1) if match else None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_match(item: dict[str, Any], *, published_at: str | None = None) -> dict[str, Any]:
    slug = _slug_from_url(item.get("url")) or item.get("id")
    status = str(item.get("status") or "").lower()
    finished = status in {"finished", "ft", "ended"}
    home_goals = _int(item.get("home_score"))
    away_goals = _int(item.get("away_score"))
    return {
        "external_id": str(slug),
        "competition_external": item.get("competition_slug"),
        "competition": item.get("competition"),
        "country": item.get("country"),
        "season": None,
        "kickoff_utc": item.get("time"),
        "home_team": item.get("home"),
        "away_team": item.get("away"),
        "home_goals": home_goals if finished else None,
        "away_goals": away_goals if finished else None,
        "home_ht": _int(item.get("home_ht_score")),
        "away_ht": _int(item.get("away_ht_score")),
        "status": "finished" if finished else (
            "live" if status in {"live", "inprogress", "1h", "2h", "ht"} else "scheduled"),
        "venue": None,
        "referee": None,
        "published_at": published_at,
        "data_status": "available" if finished else "not_available",
    }


def parse_incidents(incidents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Timeline tolérante : seules les entrées reconnues sont conservées."""
    events = []
    for incident in incidents or []:
        kind = str(incident.get("type") or incident.get("incident_type") or "").lower()
        mapping = {"goal": "goal", "card": "card", "yellowcard": "yellow_card",
                   "redcard": "red_card", "substitution": "substitution",
                   "penalty": "penalty"}
        event_type = mapping.get(kind.replace("_", "").replace(" ", ""))
        if not event_type:
            continue
        events.append({
            "minute": incident.get("minute") or incident.get("time"),
            "event_type": event_type,
            "team": incident.get("team") or incident.get("side"),
            "player": incident.get("player") or incident.get("player_name"),
            "assist": incident.get("assist"),
            "detail": incident.get("detail") or incident.get("text"),
        })
    return events


def collect(conn, client, *, limit: int = 50, detail_limit: int = 3,
            dry_run: bool = False) -> dict[str, Any]:
    stats = {"source": SOURCE_ID, "matches": 0, "details": 0, "events": 0,
             "competitions": [], "errors": []}
    params = {"sport": "football", "limit": max(1, min(int(limit), 50)), "src": SRC}
    with store.run(conn, SOURCE_ID, "/api/widget/matches/", dry_run=dry_run) as run_info:
        payload, meta = client.get_json("/api/widget/matches/", params, cache_ttl=60,
                                        allow_network=not dry_run)
        run_info["requests"] = 0 if meta.get("cached") else 1
        updated = payload.get("updated") if isinstance(payload, dict) else None
        matches = (payload or {}).get("matches") or []
        for item in matches:
            row = parse_match(item, published_at=updated)
            if not row["external_id"] or row["external_id"] == "None":
                continue
            store.upsert_match(conn, SOURCE_ID, row, commit=False)
            stats["matches"] += 1
            stats["competitions"].append(item.get("competition_slug"))
        conn.commit()
        run_info["rows"] = stats["matches"]

    for item in matches[:max(0, detail_limit)]:
        slug = _slug_from_url(item.get("url"))
        if not slug:
            continue
        path = "/api/widget/match/"
        detail_params = {"sport": "football", "slug": slug, "src": SRC}
        with store.run(conn, SOURCE_ID, path, dry_run=dry_run) as detail_run:
            detail, detail_meta = client.get_json(path, detail_params, cache_ttl=60,
                                                  allow_network=not dry_run)
            detail_run["requests"] = 0 if detail_meta.get("cached") else 1
            match = (detail or {}).get("match") or {}
            if match:
                row = parse_match(match, published_at=(detail or {}).get("updated"))
                row["external_id"] = str(match.get("id") or slug)
                store.upsert_match(conn, SOURCE_ID, row, commit=False)
                events = parse_incidents(match.get("incidents") or [])
                if events:
                    store.replace_events(conn, SOURCE_ID, row["external_id"], events)
                    stats["events"] += len(events)
                conn.commit()
                stats["details"] += 1
                detail_run["rows"] = 1 + len(events)
    stats["competitions"] = sorted({c for c in stats["competitions"] if c})
    return stats


def collect_standings(conn, client, *, slug: str, dry_run: bool = False) -> dict[str, Any]:
    path = "/api/widget/standings/"
    params = {"sport": "football", "slug": slug, "src": SRC}
    with store.run(conn, SOURCE_ID, path, dry_run=dry_run) as run_info:
        payload, meta = client.get_json(path, params, cache_ttl=600, allow_network=not dry_run)
        run_info["requests"] = 0 if meta.get("cached") else 1
        # Structure observée : {"tables": [{"group": "", "rows": [{pos, team, ...}]}]}
        rows = (payload or {}).get("tables") or []
        entries = []
        for table in rows:
            entries.extend(table.get("rows") or [])
        parsed = []
        for entry in entries:
            parsed.append({
                "team_external": entry.get("team_slug") or entry.get("slug"),
                "team_name": entry.get("team") or entry.get("name"),
                "rank": entry.get("pos") or entry.get("rank"),
                "played": entry.get("p"),
                "won": entry.get("w"),
                "drawn": entry.get("d"),
                "lost": entry.get("l"),
                "goals_for": entry.get("gf"),
                "goals_against": entry.get("ga"),
                "points": entry.get("pts"),
                "form": entry.get("form"),
            })
        parsed = [p for p in parsed if p["team_name"]]
        written = store.upsert_standings(conn, SOURCE_ID, slug, str((payload or {}).get("season") or ""), parsed)
        run_info["rows"] = written
        return {"source": SOURCE_ID, "competition": slug, "rows": written}
