from __future__ import annotations
"""Cached API-Football Match Winner odds lookup; network calls only from explicit refresh route."""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from threading import Lock

BASE_URL = "https://v3.football.api-sports.io/odds"
MIN_REQUEST_INTERVAL_SECONDS = 6.15
_last_call = 0.0
_rate_lock = Lock()

class ApiFootballOddsError(RuntimeError):
    pass


def _normal(value: object) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(value or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def extract_match_winner_odds(payload: dict, home_team: str, away_team: str) -> dict:
    response = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(response, list):
        return {}
    home_key, away_key = _normal(home_team), _normal(away_team)
    best: dict[str, dict] = {}
    for event in response:
        teams = event.get("teams") or {}
        event_home = _normal((teams.get("home") or {}).get("name"))
        event_away = _normal((teams.get("away") or {}).get("name"))
        if event_home and event_away and (event_home != home_key or event_away != away_key):
            # API's fixture-specific response is authoritative, but avoid accidentally accepting reversed teams.
            if not (event_home in home_key or home_key in event_home) or not (event_away in away_key or away_key in event_away):
                continue
        for bookmaker in event.get("bookmakers") or []:
            bookmaker_name = str(bookmaker.get("name") or "Unknown bookmaker")
            for bet in bookmaker.get("bets") or []:
                market_name = _normal(bet.get("name"))
                if market_name not in {"match winner", "1x2", "full time result"}:
                    continue
                for entry in bet.get("values") or []:
                    label = _normal(entry.get("value"))
                    if label in {"home", "1", home_key} or (event_home and label == event_home):
                        side = "home"
                    elif label in {"draw", "x", "tie"}:
                        side = "draw"
                    elif label in {"away", "2", away_key} or (event_away and label == event_away):
                        side = "away"
                    else:
                        continue
                    try:
                        odd = float(entry.get("odd"))
                    except (TypeError, ValueError):
                        continue
                    if odd <= 1:
                        continue
                    if side not in best or odd > best[side]["odd"]:
                        best[side] = {"odd": odd, "bookmaker": bookmaker_name, "market": "Match Winner"}
    return best


def fetch_odds_snapshots(fixture_id: str, home_team: str, away_team: str) -> dict:
    """Retourne toutes les cotes 1N2, bookmaker par bookmaker.

    Le cache existant ne conserve que la meilleure cote par issue ; cette
    fonction alimente le journal de snapshots sans écraser les observations.
    """
    from backend.app import api_football_provider as fixture_provider
    key = fixture_provider._api_key()
    if not str(fixture_id).isdigit():
        raise ApiFootballOddsError("Identifiant de fixture API-Football invalide.")
    url = BASE_URL + "?" + urllib.parse.urlencode({"fixture": str(fixture_id)})
    request = urllib.request.Request(url, headers={
        "x-apisports-key": key, "Accept": "application/json",
        "User-Agent": "MatchIQ-odds/1.0",
    })
    global _last_call
    try:
        with _rate_lock:
            elapsed = time.monotonic() - _last_call
            if _last_call and elapsed < MIN_REQUEST_INTERVAL_SECONDS:
                time.sleep(MIN_REQUEST_INTERVAL_SECONDS - elapsed)
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
            _last_call = time.monotonic()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ApiFootballOddsError(f"API-Football refuse la clé ou l'accès aux cotes (HTTP {exc.code}).") from exc
        if exc.code == 429:
            raise ApiFootballOddsError("Quota API-Football atteint (HTTP 429).") from exc
        raise ApiFootballOddsError(f"Erreur API-Football odds HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ApiFootballOddsError(f"Connexion API-Football odds impossible ({type(exc).__name__}).") from exc
    except json.JSONDecodeError as exc:
        raise ApiFootballOddsError("Réponse odds API-Football invalide.") from exc
    errors = payload.get("errors") or {}
    if errors:
        msg = " ".join(str(v) for v in errors.values()) if isinstance(errors, dict) else str(errors)
        raise ApiFootballOddsError(msg[:300])

    captured_at = datetime.now(timezone.utc).isoformat()
    snapshots = extract_odds_snapshots(
        payload, fixture_id=fixture_id, home_team=home_team,
        away_team=away_team, captured_at=captured_at,
    )
    return {
        "fixture_id": str(fixture_id),
        "snapshots": snapshots,
        "captured_at": captured_at,
        "raw_events": len(payload.get("response") or []),
    }


def extract_odds_snapshots(
    payload: dict, *, fixture_id: str, home_team: str, away_team: str,
    captured_at: str | None = None,
) -> list[dict]:
    """Extrait les marchés 1N2, double chance, O/U 1,5-2,5 et BTTS.

    Le payload API-Football contient déjà ces marchés dans l'événement brut.
    On ne fabrique aucune cote : seules les lignes réellement présentes sont
    conservées, avec leur bookmaker, leur ligne et leur horodatage.
    """
    home_key, away_key = _normal(home_team), _normal(away_team)
    captured_at = captured_at or datetime.now(timezone.utc).isoformat()
    snapshots = []
    for event in payload.get("response") or []:
        teams = event.get("teams") or {}
        event_home = _normal((teams.get("home") or {}).get("name"))
        event_away = _normal((teams.get("away") or {}).get("name"))
        if event_home and event_away and (event_home != home_key or event_away != away_key):
            if not (event_home in home_key or home_key in event_home) or not (event_away in away_key or away_key in event_away):
                continue
        published_at = event.get("update")
        for bookmaker in event.get("bookmakers") or []:
            bookmaker_name = str(bookmaker.get("name") or "Unknown bookmaker")
            for bet in bookmaker.get("bets") or []:
                market_name = _normal(bet.get("name"))
                for entry in bet.get("values") or []:
                    label = _normal(entry.get("value"))
                    market = None
                    side = None
                    line = str(entry.get("handicap") or "")
                    if market_name in {"match winner", "1x2", "full time result"}:
                        market = "1x2"
                        if label in {"home", "1", home_key} or (event_home and label == event_home):
                            side = "home"
                        elif label in {"draw", "x", "tie"}:
                            side = "draw"
                        elif label in {"away", "2", away_key} or (event_away and label == event_away):
                            side = "away"
                    elif market_name in {"double chance", "double chance - full time"}:
                        market = "double_chance"
                        side = {
                            "home draw": "home_draw", "draw home": "home_draw",
                            "home away": "home_away", "away home": "home_away",
                            "draw away": "draw_away", "away draw": "draw_away",
                        }.get(label)
                    elif market_name in {"goals over under", "over under", "total goals"}:
                        market = "over_under"
                        for threshold, normalized_threshold in (("1.5", "1 5"), ("2.5", "2 5")):
                            if label in {f"over {normalized_threshold}",
                                         f"under {normalized_threshold}"}:
                                side = label.split()[0]
                                line = threshold
                                break
                    elif market_name in {"both teams score", "both teams to score", "btts"}:
                        market = "btts"
                        if label in {"yes", "no"}:
                            side = label
                    if not market or not side:
                        continue
                    try:
                        odd = float(entry.get("odd"))
                    except (TypeError, ValueError):
                        continue
                    if odd <= 1:
                        continue
                    snapshots.append({
                        "fixture_id": str(fixture_id),
                        "bookmaker": bookmaker_name,
                        "market": market,
                        "line": line,
                        "selection": side,
                        "odd": odd,
                        "published_at": published_at,
                        "captured_at": captured_at,
                        "kind": "pre_match",
                        "source": "api_football",
                        "raw_json": json.dumps(event, ensure_ascii=False),
                    })
    return snapshots


def fetch_odds_for_fixture(fixture_id: str, home_team: str, away_team: str) -> dict:
    from backend.app import api_football_provider as fixture_provider
    key = fixture_provider._api_key()
    if not str(fixture_id).isdigit():
        raise ApiFootballOddsError("Identifiant de fixture API-Football invalide.")
    url = BASE_URL + "?" + urllib.parse.urlencode({"fixture": str(fixture_id)})
    request = urllib.request.Request(url, headers={"x-apisports-key": key, "Accept": "application/json", "User-Agent": "MatchIQ-odds/1.0"})
    global _last_call
    try:
        with _rate_lock:
            elapsed = time.monotonic() - _last_call
            if _last_call and elapsed < MIN_REQUEST_INTERVAL_SECONDS:
                time.sleep(MIN_REQUEST_INTERVAL_SECONDS - elapsed)
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
            _last_call = time.monotonic()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ApiFootballOddsError(f"API-Football refuse la clé ou l'accès aux cotes (HTTP {exc.code}).") from exc
        if exc.code == 429:
            raise ApiFootballOddsError("Quota API-Football atteint (HTTP 429).") from exc
        raise ApiFootballOddsError(f"Erreur API-Football odds HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ApiFootballOddsError(f"Connexion API-Football odds impossible ({type(exc).__name__}).") from exc
    except json.JSONDecodeError as exc:
        raise ApiFootballOddsError("Réponse odds API-Football invalide.") from exc
    errors = payload.get("errors") or {}
    if errors:
        msg = " ".join(str(v) for v in errors.values()) if isinstance(errors, dict) else str(errors)
        raise ApiFootballOddsError(msg[:300])
    return {
        "fixture_id": str(fixture_id),
        "odds": extract_match_winner_odds(payload, home_team, away_team),
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "raw_events": len(payload.get("response") or []),
    }
