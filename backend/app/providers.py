"""Explicit adapters for optional public football data providers.

OpenLigaDB provides calendars/results, not a bookmaker-odds feed. The adapter
normalizes only fields actually returned by the provider and never invents odds
or player statistics.
"""
from __future__ import annotations

from datetime import datetime, timezone
import copy
import re
import threading
import time
from typing import Any

import httpx

OPENLIGADB_BASE = "https://api.openligadb.de"
USER_AGENT = "MatchIQ-local/0.3 (personal football analysis)"
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.RLock()


class ProviderError(RuntimeError):
    """A data provider is unreachable or returned an unexpected response."""


def _safe_shortcut(value: str) -> str:
    shortcut = str(value or "").strip().lower()
    if not shortcut or len(shortcut) > 20 or not re.fullmatch(r"[a-z0-9-]+", shortcut):
        raise ValueError("Le code de compétition doit contenir uniquement des lettres, chiffres ou tirets.")
    return shortcut


def _fetch_json(url: str, *, timeout: float = 10.0, cache_ttl: int = 300) -> Any:
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(url)
        if cached and now - cached[0] < cache_ttl:
            return copy.deepcopy(cached[1])
    try:
        response = httpx.get(url, timeout=timeout, headers={"User-Agent": USER_AGENT})
        if response.status_code == 429:
            raise ProviderError("OpenLigaDB limite temporairement les requêtes (HTTP 429). Attends avant de réessayer.")
        response.raise_for_status()
        payload = response.json()
    except ProviderError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise ProviderError(
            f"OpenLigaDB est momentanément indisponible ou a renvoyé une réponse invalide ({type(exc).__name__})."
        ) from exc
    with _CACHE_LOCK:
        _CACHE[url] = (time.monotonic(), copy.deepcopy(payload))
    return payload


def _score_from_match(item: dict[str, Any]) -> tuple[int | None, int | None]:
    results = item.get("matchResults") or []
    final = next((r for r in results if r.get("resultTypeID") == 2), None)
    if final is None:
        final = next(
            (r for r in results if str(r.get("resultTypeKind", "")).lower() in {"after90minutes", "afterextratime", "afterpenalties"}),
            None,
        )
    if final is None:
        final = next((r for r in results if "end" in str(r.get("resultTypeName", "")).lower()), None)
    if final:
        try:
            return int(final["pointsTeam1"]), int(final["pointsTeam2"])
        except (KeyError, TypeError, ValueError):
            pass
    return None, None


def _normalize_match(item: dict[str, Any], *, shortcut: str, season: int) -> dict[str, Any] | None:
    match_id = item.get("matchID")
    team1 = item.get("team1") or {}
    team2 = item.get("team2") or {}
    kickoff = item.get("matchDateTimeUTC") or item.get("matchDateTime")
    home = team1.get("teamName") if isinstance(team1, dict) else None
    away = team2.get("teamName") if isinstance(team2, dict) else None
    if match_id is None or not kickoff or not home or not away:
        return None
    home_score, away_score = _score_from_match(item)

    # MatchIQ: ignorer les scores d'un match dont le coup d'envoi est futur.
    try:
        kickoff_dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
        if kickoff_dt.tzinfo is None:
            kickoff_dt = kickoff_dt.replace(tzinfo=timezone.utc)
        if kickoff_dt > datetime.now(timezone.utc):
            home_score, away_score = None, None
    except (TypeError, ValueError):
        pass

    return {
        "id": f"openligadb-{match_id}",
        "competition": str(item.get("leagueName") or f"{shortcut.upper()} {season}"),
        "home_team": str(home),
        "away_team": str(away),
        "kickoff": str(kickoff),
        "home_score": home_score,
        "away_score": away_score,
        "data_source": "openligadb",
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }



def _is_football_competition(item: dict[str, Any], shortcut: str) -> bool:
    """Évite les sports non football lorsque la source fournit ce champ."""
    import unicodedata

    sport = item.get("sport")
    if isinstance(sport, dict):
        sport_name = sport.get("sportName") or sport.get("name") or ""
    elif isinstance(sport, str):
        sport_name = sport
    else:
        sport_name = item.get("sportName") or ""

    sport_name = str(sport_name).strip()
    if sport_name:
        normalized = unicodedata.normalize(
            "NFKD", sport_name.replace("ß", "ss")
        ).encode("ascii", "ignore").decode("ascii").casefold()
        return normalized in {"fussball", "football", "soccer"}

    # Certains tests ou anciens enregistrements n'incluent pas le sport.
    # Dans ce cas, ne conserver que des codes explicitement reconnus.
    known_football_shortcuts = {
        "bl1", "bl2", "bl3", "pl", "la1", "it1", "fr1",
        "ned1", "por1", "aut1", "ch1", "eng1", "esp1",
        "ucl", "el", "uecl", "dfb", "wm26", "ffb1", "ffb2",
    }
    return str(shortcut or "").strip().lower() in known_football_shortcuts


def is_recommended_league(shortcut: str, name: str) -> bool:
    """Recommandations réservées aux compétitions européennes principales."""
    code = str(shortcut or "").strip().lower()
    top_competitions = {
        "bl1", "pl", "la1", "it1", "fr1",
        "ned1", "por1", "eng1", "esp1",
        "aut1", "ch1", "ucl", "el", "uecl",
    }
    return code in top_competitions

def fetch_openligadb_available_leagues(season: int, *, timeout: float = 10.0) -> list[dict[str, Any]]:
    if not 1990 <= int(season) <= 2100:
        raise ValueError("Saison invalide.")
    payload = _fetch_json(f"{OPENLIGADB_BASE}/getavailableleagues/{int(season)}", timeout=timeout, cache_ttl=1800)
    if not isinstance(payload, list):
        raise ProviderError("Réponse OpenLigaDB inattendue : une liste de compétitions était attendue.")

    leagues: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_shortcut = str(item.get("leagueShortcut") or "").strip().lower()
        if not raw_shortcut:
            continue
        try:
            _safe_shortcut(raw_shortcut)
        except ValueError:
            continue
        if not _is_football_competition(item, raw_shortcut):
            continue
        shortcut = str(item.get("leagueShortcut") or "").strip().lower()
        name = str(item.get("leagueName") or shortcut.upper()).strip()
        try:
            league_season = int(item.get("leagueSeason", season))
        except (TypeError, ValueError):
            league_season = int(season)
        if not shortcut or not name:
            continue
        key = (shortcut, league_season)
        if key in seen:
            continue
        seen.add(key)
        leagues.append({
            "league_shortcut": shortcut,
            "league_name": name,
            "season": league_season,
            "league_id": item.get("leagueId"),
            "recommended": is_recommended_league(shortcut, name),
        })
    leagues.sort(key=lambda x: (not x["recommended"], x["league_name"].casefold(), x["league_shortcut"]))
    return leagues


def fetch_openligadb_season_matches(league_shortcut: str, season: int, *, timeout: float = 10.0) -> list[dict[str, Any]]:
    shortcut = _safe_shortcut(league_shortcut)
    if not 1990 <= int(season) <= 2100:
        raise ValueError("Saison invalide.")
    payload = _fetch_json(f"{OPENLIGADB_BASE}/getmatchdata/{shortcut}/{int(season)}", timeout=timeout)
    if not isinstance(payload, list):
        raise ProviderError("Réponse OpenLigaDB inattendue : une liste de matchs était attendue.")
    normalized = [_normalize_match(item, shortcut=shortcut, season=int(season)) for item in payload if isinstance(item, dict)]
    return [item for item in normalized if item is not None]


def fetch_openligadb_matches(
    league_shortcut: str,
    season: int,
    group_order_id: int,
    *,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    shortcut = _safe_shortcut(league_shortcut)
    if not 1990 <= int(season) <= 2100:
        raise ValueError("Saison invalide.")
    if not 0 <= int(group_order_id) <= 100:
        raise ValueError("Journée/groupe invalide.")
    payload = _fetch_json(
        f"{OPENLIGADB_BASE}/getmatchdata/{shortcut}/{int(season)}/{int(group_order_id)}",
        timeout=timeout,
    )
    if not isinstance(payload, list):
        raise ProviderError("Réponse OpenLigaDB inattendue : une liste de matchs était attendue.")
    normalized = [_normalize_match(item, shortcut=shortcut, season=int(season)) for item in payload if isinstance(item, dict)]
    return [item for item in normalized if item is not None]
