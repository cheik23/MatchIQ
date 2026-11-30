"""AU Odds (lucasfox.dev) : cotes 1X2, spreads, totaux.

100 requêtes/jour sans clé, 11 bookmakers australiens + Pinnacle, marchés
principaux uniquement (h2h, spreads, totals). Aucune cote de clôture n'est
inventée : `captured_at` est celui du fournisseur, et la fraîcheur est stockée
telle quelle.
"""
from __future__ import annotations

from typing import Any

from backend.app.sources import store

SOURCE_ID = "au_odds"
BASE_URL = "https://lucasfox.dev/odds-api"
ATTRIBUTION = "Odds API by lucasfox.dev"


def parse_quote(quote: dict[str, Any]) -> dict[str, Any] | None:
    event = quote.get("event") or {}
    try:
        odds = float(quote.get("decimal_odds"))
    except (TypeError, ValueError):
        return None
    if odds <= 1.0:
        return None
    return {
        "event_external": str(quote.get("event_id") or event.get("event_id") or ""),
        "bookmaker": str(quote.get("bookmaker_key") or quote.get("bookmaker_name") or "unknown"),
        "market": str(quote.get("market_key") or "h2h"),
        "selection": str(quote.get("selection") or ""),
        "line": quote.get("line"),
        "decimal_odds": odds,
        "captured_at": quote.get("captured_at"),
        "freshness_seconds": quote.get("freshness_seconds"),
        "devigged_p": quote.get("devigged_p"),
        "home_team": event.get("home_team"),
        "away_team": event.get("away_team"),
        "commence_time": event.get("commence_time"),
    }


def collect(conn, client, *, limit: int = 100, since_hours: int = 24,
            dry_run: bool = False) -> dict[str, Any]:
    path = "/v1/latest"
    params = {"limit": max(1, min(int(limit), 100)), "since_hours": max(1, min(int(since_hours), 24))}
    stats = {"source": SOURCE_ID, "quotes": 0, "events": 0, "books": set(),
             "tier": None, "freshness_seconds": None, "market_scope": None}
    with store.run(conn, SOURCE_ID, path, dry_run=dry_run) as run_info:
        payload, meta = client.get_json(path, params, cache_ttl=60, allow_network=not dry_run)
        run_info["requests"] = 0 if meta.get("cached") else 1
        body = payload or {}
        stats["tier"] = body.get("tier")
        stats["market_scope"] = body.get("market_scope")
        stats["freshness_seconds"] = body.get("freshness_seconds")
        quotes = [parse_quote(q) for q in (body.get("quotes") or [])]
        quotes = [q for q in quotes if q and q["event_external"] and q["selection"]]
        written = store.upsert_quotes(conn, SOURCE_ID, quotes)
        run_info["rows"] = written
        stats["quotes"] = written
        stats["events"] = len({q["event_external"] for q in quotes})
        stats["books"] = sorted({q["bookmaker"] for q in quotes})
    return stats


def collect_history(conn, client, *, event_id: str, market: str = "h2h",
                    dry_run: bool = False) -> dict[str, Any]:
    """Historique de prix d'un événement, pour le suivi de mouvement."""
    path = "/v1/history"
    params = {"event_id": event_id, "market_key": market, "limit": 500}
    with store.run(conn, SOURCE_ID, path, dry_run=dry_run) as run_info:
        payload, meta = client.get_json(path, params, cache_ttl=60, allow_network=not dry_run)
        run_info["requests"] = 0 if meta.get("cached") else 1
        points = [parse_quote(p) for p in (payload or {}).get("points") or []]
        points = [p for p in points if p]
        written = store.upsert_quotes(conn, SOURCE_ID, points)
        run_info["rows"] = written
        return {"source": SOURCE_ID, "event_id": event_id, "points": written}
