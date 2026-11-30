from __future__ import annotations
"""Optional API-FOOTBALL fixtures provider.

Requires API_FOOTBALL_KEY or ~/.config/matchiq/api_football_key.
Uses one request per calendar day, a 48-hour cache, and a protected local
quota. Recent final results can be refreshed explicitly with a bounded past window.
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_URL = "https://v3.football.api-sports.io/fixtures"
PARIS = ZoneInfo("Europe/Paris")
USER_AGENT = "MatchIQ-calendar/1.0"
CACHE_TTL_SECONDS = 48 * 60 * 60
MAX_NETWORK_REQUESTS_PER_DAY = 20
MIN_DAILY_QUOTA_RESERVE = 5
MAX_DAYS_PER_REFRESH = 30

class ApiFootballError(RuntimeError):
    pass

class ApiFootballConfigurationError(ApiFootballError):
    pass


class ApiFootballDateUnavailable(ApiFootballError):
    """Date non accessible avec l'offre API actuelle."""
    pass


def _api_key() -> str:
    value = os.environ.get("API_FOOTBALL_KEY", "").strip() or os.environ.get("APISPORTS_API_KEY", "").strip()
    if value:
        return value
    key_file = Path.home() / ".config" / "matchiq" / "api_football_key"
    try:
        value = key_file.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not value:
        raise ApiFootballConfigurationError(
            "Clé absente. Place la clé API-FOOTBALL dans ~/.config/matchiq/api_football_key (droits 600) ou définis API_FOOTBALL_KEY."
        )
    return value


def is_configured() -> bool:
    try:
        return bool(_api_key())
    except ApiFootballConfigurationError:
        return False


def normalize_fixture(item: dict, today: date, last_day: date) -> tuple[dict | None, str | None]:
    fixture = item.get("fixture") or {}
    league = item.get("league") or {}
    teams = item.get("teams") or {}
    home = str((teams.get("home") or {}).get("name") or "").strip()
    away = str((teams.get("away") or {}).get("name") or "").strip()
    fixture_id = fixture.get("id")
    if not fixture_id or not home or not away or home.casefold() == away.casefold():
        return None, "invalid_fixture"
    try:
        stamp = fixture.get("timestamp")
        if stamp is not None:
            kickoff = datetime.fromtimestamp(float(stamp), tz=timezone.utc)
        else:
            raw = str(fixture.get("date") or "")
            kickoff = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if kickoff.tzinfo is None:
                kickoff = kickoff.replace(tzinfo=timezone.utc)
            kickoff = kickoff.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None, "invalid_kickoff"
    local_day = kickoff.astimezone(PARIS).date()
    if not (today <= local_day <= last_day):
        return None, "outside_window"
    league_name = str(league.get("name") or "Compétition inconnue").strip()
    country = str(league.get("country") or "International").strip()
    country_map = {
        "england": "Angleterre", "germany": "Allemagne", "spain": "Espagne",
        "italy": "Italie", "france": "France", "netherlands": "Pays-Bas",
        "portugal": "Portugal", "scotland": "Écosse", "belgium": "Belgique",
        "turkey": "Turquie", "united states": "États-Unis", "usa": "États-Unis",
        "brazil": "Brésil", "argentina": "Argentine", "japan": "Japon",
        "south korea": "Corée du Sud", "saudi-arabia": "Arabie saoudite",
        "saudi arabia": "Arabie saoudite", "world": "International",
        "africa": "International", "europe": "International", "asia": "International",
        "north-america": "International", "south-america": "International",
    }
    country = country_map.get(country.casefold(), country)
    competition = f"{country} · {league_name}"
    goals = item.get("goals") or {}
    def score(value):
        return value if isinstance(value, int) and value >= 0 else None
    return {
        "id": f"api-football:{fixture_id}",
        "competition": competition,
        "home_team": home,
        "away_team": away,
        "kickoff": kickoff.isoformat(),
        "fixture_status": str(((fixture.get("status") or {}).get("short") or "")).upper(),
        "home_score": score(goals.get("home")),
        "away_score": score(goals.get("away")),
        "data_source": "api_football",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }, None


def _cache_path(start: date, end: date) -> Path:
    return Path.home() / ".cache" / "matchiq" / "api_football" / f"fixtures_{start.isoformat()}_{end.isoformat()}.json"



def _save_json_safely(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _request_window(
    start: date, end: date, key: str, *, force_refresh: bool = False
) -> tuple[dict, int | None, int | None, bool]:
    # API-FOOTBALL accepte ici une date précise, pas une plage from/to seule.
    if start != end:
        raise ApiFootballError("Chaque requête calendrier doit cibler une seule date.")

    cache_file = _cache_path(start, end)
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()

    try:
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        age = now - float(cached.get("cached_at", 0))
        if (not force_refresh) and age < CACHE_TTL_SECONDS and isinstance(cached.get("payload"), dict):
            return (
                cached["payload"],
                cached.get("daily_remaining"),
                cached.get("minute_remaining"),
                True,
            )
    except (OSError, ValueError, TypeError):
        pass

    # Compteur persistant : plusieurs actualisations le même jour ne peuvent
    # pas contourner le plafond local.
    usage_day = datetime.now(timezone.utc).date().isoformat()
    usage_file = cache_file.parent / f"usage_{usage_day}.json"
    try:
        usage = json.loads(usage_file.read_text(encoding="utf-8"))
        if usage.get("date") != usage_day:
            usage = {}
    except (OSError, ValueError, TypeError):
        usage = {}

    usage = {
        "date": usage_day,
        "requests": int(usage.get("requests", 0)),
        "last_request_at": float(usage.get("last_request_at", 0)),
        "daily_remaining": usage.get("daily_remaining"),
    }

    if usage["requests"] >= MAX_NETWORK_REQUESTS_PER_DAY:
        raise ApiFootballError(
            "Plafond local atteint : 20 requêtes calendrier maximum par jour."
        )

    remaining = usage.get("daily_remaining")
    try:
        if remaining is not None and int(remaining) <= MIN_DAILY_QUOTA_RESERVE:
            raise ApiFootballError(
                "Réserve quotidienne atteinte : arrêt pour protéger les 5 requêtes restantes."
            )
    except (TypeError, ValueError):
        pass

    # 6,2 secondes entre appels : moins de 10 requêtes par minute.
    delay = 6.2 - (time.time() - usage["last_request_at"])
    if delay > 0:
        time.sleep(delay)

    # Compter la tentative avant le réseau, même en cas d'erreur.
    usage["requests"] += 1
    usage["last_request_at"] = time.time()
    _save_json_safely(usage_file, usage)

    query = urllib.parse.urlencode({
        "date": start.isoformat(),
        "timezone": "Europe/Paris",
    })
    request = urllib.request.Request(
        f"{BASE_URL}?{query}",
        headers={
            "x-apisports-key": key,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )

    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
            daily = response.headers.get("x-ratelimit-requests-remaining")
            minute = response.headers.get("X-RateLimit-Remaining")
    except urllib.error.HTTPError as exc:
        header_remaining = exc.headers.get("x-ratelimit-requests-remaining")
        if header_remaining is not None:
            try:
                usage["daily_remaining"] = int(header_remaining)
                _save_json_safely(usage_file, usage)
            except ValueError:
                pass
        if exc.code == 429:
            raise ApiFootballError(
                "API-FOOTBALL HTTP 429 : quota ou limite de débit atteint."
            ) from exc
        if exc.code in (401, 403):
            raise ApiFootballConfigurationError(
                f"Clé ou droits API-FOOTBALL refusés (HTTP {exc.code})."
            ) from exc
        raise ApiFootballError(
            f"API-FOOTBALL HTTP {exc.code} pour la date {start.isoformat()}."
        ) from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ApiFootballError(
            f"Échec réseau/API-FOOTBALL ({type(exc).__name__})."
        ) from exc

    if not isinstance(payload, dict):
        raise ApiFootballError("Réponse API-FOOTBALL inattendue.")

    try:
        usage["daily_remaining"] = int(daily) if daily is not None else usage.get("daily_remaining")
    except (ValueError, TypeError):
        pass
    _save_json_safely(usage_file, usage)

    errors = payload.get("errors")
    if errors:
        message = (
            " ".join(str(v) for v in errors.values())
            if isinstance(errors, dict)
            else str(errors)
        )
        lowered = message.casefold()

        if (
            "do not have access to this date" in lowered
            or "not have access to this date" in lowered
            or (
                "free plan" in lowered
                and "date" in lowered
                and "try from" in lowered
            )
        ):
            raise ApiFootballDateUnavailable(
                f"Date non accessible : {start.isoformat()}. "
                f"Détail : {message[:250]}"
            )

        if any(word in lowered for word in ("rate", "limit", "quota", "requests")):
            raise ApiFootballError(
                "API-FOOTBALL a signalé une limite de quota ou de débit."
            )
        safe_message = re.sub(
            r"(?i)(api[-_ ]?key|authorization|token)\\s*[:=]\\s*\\S+",
            r"\\1=[MASQUE]",
            message,
        )
        raise ApiFootballError(
            f"API-FOOTBALL a refusé la date {start.isoformat()}. "
            f"Détail API : {safe_message[:300]}"
        )

    try:
        _save_json_safely(cache_file, {
            "cached_at": now,
            "payload": payload,
            "daily_remaining": int(daily) if daily is not None else None,
            "minute_remaining": int(minute) if minute is not None else None,
        })
    except (OSError, ValueError, TypeError):
        pass

    return (
        payload,
        int(daily) if daily is not None else None,
        int(minute) if minute is not None else None,
        False,
    )




def _today_attempt_count() -> int:
    usage_day = datetime.now(timezone.utc).date().isoformat()
    usage_file = (
        Path.home() / ".cache" / "matchiq" / "api_football"
        / f"usage_{usage_day}.json"
    )
    try:
        data = json.loads(usage_file.read_text(encoding="utf-8"))
        return max(0, int(data.get("requests", 0)))
    except (OSError, ValueError, TypeError):
        return 0


def fetch_api_football_fixtures(days_ahead: int = 30, start_date: str | None = None) -> dict:
    days = min(MAX_DAYS_PER_REFRESH, max(1, int(days_ahead)))
    today = datetime.now(PARIS).date()
    if start_date:
        try:
            window_start = datetime.strptime(start_date, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ApiFootballError("start_date doit respecter le format YYYY-MM-DD.") from exc
        if window_start < today or window_start > today + timedelta(days=MAX_DAYS_PER_REFRESH - 1):
            raise ApiFootballError("La date ciblée doit se situer entre aujourd'hui et l'horizon maximal du fournisseur.")
        if window_start + timedelta(days=days - 1) > today + timedelta(days=MAX_DAYS_PER_REFRESH - 1):
            raise ApiFootballError("La fenêtre ciblée dépasse l'horizon maximal du fournisseur.")
    else:
        window_start = today
    last_day = window_start + timedelta(days=days - 1)
    key = _api_key()
    initial_attempt_count = _today_attempt_count()

    failures: list[str] = []
    items: list[dict] = []
    seen_ids: set[str] = set()
    raw_count = 0
    invalid = 0
    successful_days = 0
    network_requests = 0
    cache_hits = 0
    daily_remaining = None
    minute_remaining = None

    for offset in range(days):
        target_day = window_start + timedelta(days=offset)
        try:
            payload, daily, minute, cache_hit = _request_window(
                target_day, target_day, key
            )
        except ApiFootballConfigurationError:
            raise
        except ApiFootballError as exc:
            message = str(exc)
            failures.append(f"{target_day.isoformat()}: {message}")
            # Ne pas multiplier les requêtes après la première erreur source.
            break

        successful_days += 1
        if cache_hit:
            cache_hits += 1
        else:
            network_requests += 1
            if daily is not None:
                daily_remaining = daily
            if minute is not None:
                minute_remaining = minute

        response = payload.get("response", [])
        if not isinstance(response, list):
            failures.append(
                f"{target_day.isoformat()}: réponse calendrier sans liste de matchs."
            )
            continue

        raw_count += len(response)
        paging = payload.get("paging") or {}
        if int(paging.get("total", 1) or 1) > 1:
            failures.append(
                f"{target_day.isoformat()}: pagination multiple; seule la première page a été lue."
            )

        for record in response:
            if not isinstance(record, dict):
                invalid += 1
                continue
            row, reason = normalize_fixture(record, window_start, last_day)
            if reason in {"invalid_fixture", "invalid_kickoff"}:
                invalid += 1
            if not row or row["id"] in seen_ids:
                continue
            seen_ids.add(row["id"])
            items.append(row)

    # Inclure aussi les appels ayant renvoyé une erreur, pas seulement
    # les réponses réussies.
    attempts_during_run = max(
        0, _today_attempt_count() - initial_attempt_count
    )
    network_requests = max(network_requests, attempts_during_run)

    items.sort(key=lambda row: (
        row["kickoff"], row["competition"], row["home_team"]
    ))

    return {
        "status": "ok" if successful_days else "error",
        "source": "API-FOOTBALL v3",
        "window_start": window_start.isoformat(),
        "window_end": last_day.isoformat(),
        "days_requested": days,
        "days_processed": successful_days,
        "network_requests_made": network_requests,
        "cache_hits": cache_hits,
        "daily_quota_remaining": daily_remaining,
        "per_minute_quota_remaining": minute_remaining,
        "raw_fixtures_scanned": raw_count,
        "fixtures_found": len(items),
        "competitions_with_fixtures": len({
            item["competition"] for item in items
        }),
        "invalid_fixtures_skipped": invalid,
        "items": items,
        "failures": failures,
        "note": (
            "Recherche par date, cache de 48 heures, maximum local de "
            "20 tentatives API par jour avec réserve quotidienne de 5 "
            "requêtes lorsque le quota API est communiqué. "
            "L'horizon demandé peut être partiellement couvert si le plafond est atteint."
        ),
    }



FINAL_FIXTURE_STATUSES = frozenset({"FT", "AET", "PEN"})


def fetch_api_football_results(days_back: int = 3) -> dict:
    """Fetch only final scores from a bounded window of previous Paris dates.

    Every date uses the existing _request_window quota counter and rate limiter.
    force_refresh bypasses stale fixture cache entries but does not bypass quota.
    The current date is intentionally excluded because some matches may still be live.
    """
    days = min(7, max(1, int(days_back)))
    today = datetime.now(PARIS).date()
    last_day = today - timedelta(days=1)
    window_start = last_day - timedelta(days=days - 1)
    key = _api_key()
    initial_attempt_count = _today_attempt_count()

    failures: list[str] = []
    items: list[dict] = []
    seen_ids: set[str] = set()
    successful_days = 0
    network_requests = 0
    daily_remaining = None
    minute_remaining = None
    raw_count = 0
    skipped_non_final = 0
    skipped_without_score = 0

    for offset in range(days):
        target_day = window_start + timedelta(days=offset)
        try:
            payload, daily, minute, cache_hit = _request_window(
                target_day, target_day, key, force_refresh=True
            )
        except ApiFootballConfigurationError:
            raise
        except ApiFootballDateUnavailable as exc:
            failures.append(f"{target_day.isoformat()}: {exc}")
            continue
        except ApiFootballError as exc:
            failures.append(f"{target_day.isoformat()}: {exc}")
            break

        successful_days += 1
        if not cache_hit:
            network_requests += 1
        if daily is not None:
            daily_remaining = daily
        if minute is not None:
            minute_remaining = minute

        response = payload.get("response", [])
        if not isinstance(response, list):
            failures.append(f"{target_day.isoformat()}: réponse sans liste de matchs.")
            continue
        raw_count += len(response)

        for record in response:
            if not isinstance(record, dict):
                continue
            fixture = record.get("fixture") or {}
            status = str(((fixture.get("status") or {}).get("short")) or "").upper()
            if status not in FINAL_FIXTURE_STATUSES:
                skipped_non_final += 1
                continue
            row, reason = normalize_fixture(record, window_start, last_day)
            if not row:
                if reason == "outside_window":
                    continue
                continue
            if row.get("home_score") is None or row.get("away_score") is None:
                skipped_without_score += 1
                continue
            row["fixture_status"] = status
            if row["id"] in seen_ids:
                continue
            seen_ids.add(row["id"])
            items.append(row)

    attempts_during_run = max(0, _today_attempt_count() - initial_attempt_count)
    network_requests = max(network_requests, attempts_during_run)
    items.sort(key=lambda row: (row["kickoff"], row["competition"], row["home_team"]))

    return {
        "status": "ok" if successful_days else "error",
        "source": "API-FOOTBALL v3 recent final results",
        "window_start": window_start.isoformat(),
        "window_end": last_day.isoformat(),
        "days_requested": days,
        "days_processed": successful_days,
        "network_requests_made": network_requests,
        "daily_quota_remaining": daily_remaining,
        "per_minute_quota_remaining": minute_remaining,
        "raw_fixtures_scanned": raw_count,
        "final_results_found": len(items),
        "skipped_non_final": skipped_non_final,
        "skipped_without_score": skipped_without_score,
        "items": items,
        "failures": failures,
        "note": (
            "Résultats terminés uniquement (FT/AET/PEN), dates précédentes à aujourd'hui, "
            "cache contourné pour cette récupération explicite, compteur local et "
            "limiteur de débit existants conservés. Aucun appel n'est automatique."
        ),
    }

def _quota_remaining(key: str | None = None) -> int:
    """Lit le quota quotidien via /status, sans consommer le quota journalier."""
    import json
    import urllib.request

    token = key or _api_key()
    request = urllib.request.Request(
        "https://v3.football.api-sports.io/status",
        headers={
            "x-apisports-key": token,
            "Accept": "application/json",
            "User-Agent": "MatchIQ-quota/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))

    errors = payload.get("errors") or {}
    if errors:
        raise RuntimeError("API-Football /status a signalé une erreur.")

    body = payload.get("response") or {}
    requests_info = body.get("requests") or {}
    current = requests_info.get("current")
    limit_day = requests_info.get("limit_day")

    if current is None or limit_day is None:
        raise RuntimeError("Le quota quotidien est absent de la réponse /status.")

    current = int(current)
    limit_day = int(limit_day)
    if current < 0 or limit_day < 0:
        raise RuntimeError("Valeurs de quota invalides.")

    return max(0, limit_day - current)


def _request_detail(endpoint: str, params: dict[str, str]) -> dict:
    """Requête API-Football de détail, comptée dans le même plafond local que le calendrier."""
    key = _api_key()
    if endpoint not in {"fixtures/lineups", "injuries", "leagues", "teams", "players/squads", "players"}:
        raise ApiFootballError("Endpoint de détail API-Football non autorisé.")
    usage_day = datetime.now(timezone.utc).date().isoformat()
    usage_file = Path.home() / ".cache" / "matchiq" / "api_football" / f"usage_{usage_day}.json"
    try:
        usage = json.loads(usage_file.read_text(encoding="utf-8"))
        if usage.get("date") != usage_day:
            usage = {}
    except (OSError, ValueError, TypeError):
        usage = {}
    usage = {
        "date": usage_day,
        "requests": int(usage.get("requests", 0)),
        "last_request_at": float(usage.get("last_request_at", 0)),
        "daily_remaining": usage.get("daily_remaining"),
    }
    if usage["requests"] >= MAX_NETWORK_REQUESTS_PER_DAY:
        raise ApiFootballError("Plafond local API-Football atteint (20 requêtes/jour, calendrier et détails cumulés).")
    try:
        if usage["daily_remaining"] is not None and int(usage["daily_remaining"]) <= MIN_DAILY_QUOTA_RESERVE:
            raise ApiFootballError("Réserve API-Football atteinte : détail non interrogé.")
    except (TypeError, ValueError):
        pass
    delay = 6.2 - (time.time() - usage["last_request_at"])
    if delay > 0:
        time.sleep(delay)
    usage["requests"] += 1
    usage["last_request_at"] = time.time()
    _save_json_safely(usage_file, usage)

    query = urllib.parse.urlencode(params)
    url = f"https://v3.football.api-sports.io/{endpoint}?{query}"
    request = urllib.request.Request(url, headers={
        "x-apisports-key": key, "Accept": "application/json", "User-Agent": "MatchIQ-team-data/1.0",
    }, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
            daily = response.headers.get("x-ratelimit-requests-remaining")
            minute = response.headers.get("X-RateLimit-Remaining")
    except urllib.error.HTTPError as exc:
        daily = exc.headers.get("x-ratelimit-requests-remaining")
        if daily is not None:
            try:
                usage["daily_remaining"] = int(daily)
                _save_json_safely(usage_file, usage)
            except ValueError:
                pass
        if exc.code == 429:
            raise ApiFootballError("API-Football HTTP 429 : quota ou débit atteint.") from exc
        if exc.code in (401, 403):
            raise ApiFootballConfigurationError(f"Clé ou droits API-Football refusés (HTTP {exc.code}).") from exc
        raise ApiFootballError(f"API-Football {endpoint} HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ApiFootballError(f"Échec API-Football {endpoint} ({type(exc).__name__}).") from exc
    try:
        usage["daily_remaining"] = int(daily) if daily is not None else usage.get("daily_remaining")
    except (TypeError, ValueError):
        pass
    _save_json_safely(usage_file, usage)
    if not isinstance(payload, dict):
        raise ApiFootballError("Réponse détail API-Football inattendue.")
    errors = payload.get("errors") or {}
    if errors:
        message = " ".join(str(v) for v in errors.values()) if isinstance(errors, dict) else str(errors)
        raise ApiFootballError(f"API-Football {endpoint} : {message[:250]}")
    response_rows = payload.get("response")
    if not isinstance(response_rows, list):
        raise ApiFootballError(f"Réponse API-Football {endpoint} sans tableau response.")
    return {
        "items": response_rows,
        "results": payload.get("results"),
        "paging": payload.get("paging"),
        "daily_quota_remaining": usage.get("daily_remaining"),
        "per_minute_quota_remaining": int(minute) if minute is not None and str(minute).isdigit() else None,
        "requests_today": usage["requests"],
    }


def fetch_fixture_lineups(fixture_id: str) -> tuple[list[dict], dict]:
    if not str(fixture_id).isdigit():
        raise ApiFootballError("Identifiant fixture API-Football invalide pour les compositions.")
    result = _request_detail("fixtures/lineups", {"fixture": str(fixture_id)})
    return [x for x in result["items"] if isinstance(x, dict)], {
        "source": "API-Football", "fixture_id": str(fixture_id),
        "daily_quota_remaining": result.get("daily_quota_remaining"),
        "requests_today": result.get("requests_today"), "results": result.get("results"),
    }


def fetch_fixture_injuries(fixture_id: str) -> tuple[list[dict], dict]:
    if not str(fixture_id).isdigit():
        raise ApiFootballError("Identifiant fixture API-Football invalide pour les blessures.")
    result = _request_detail("injuries", {"fixture": str(fixture_id)})
    return [x for x in result["items"] if isinstance(x, dict)], {
        "source": "API-Football", "fixture_id": str(fixture_id),
        "daily_quota_remaining": result.get("daily_quota_remaining"),
        "requests_today": result.get("requests_today"), "results": result.get("results"),
    }



def fetch_league_teams(league_id: int, season: int) -> tuple[list[dict], dict]:
    if int(league_id) <= 0 or not 1990 <= int(season) <= 2100:
        raise ApiFootballError("Identifiants ligue/saison API-Football invalides.")
    result = _request_detail("teams", {"league": str(int(league_id)), "season": str(int(season))})
    return [x for x in result["items"] if isinstance(x, dict)], {
        "source": "API-Football", "league_id": int(league_id), "season": int(season),
        "daily_quota_remaining": result.get("daily_quota_remaining"),
        "requests_today": result.get("requests_today"), "results": result.get("results"),
        "paging": result.get("paging"),
    }


def fetch_player_squad(team_id: int) -> tuple[list[dict], dict]:
    if int(team_id) <= 0:
        raise ApiFootballError("Identifiant équipe API-Football invalide.")
    result = _request_detail("players/squads", {"team": str(int(team_id))})
    return [x for x in result["items"] if isinstance(x, dict)], {
        "source": "API-Football", "team_id": int(team_id),
        "daily_quota_remaining": result.get("daily_quota_remaining"),
        "requests_today": result.get("requests_today"), "results": result.get("results"),
        "paging": result.get("paging"),
    }


def fetch_league_player_statistics(league_id: int, season: int, page: int = 1) -> tuple[list[dict], dict]:
    if int(league_id) <= 0 or not 1990 <= int(season) <= 2100 or int(page) < 1:
        raise ApiFootballError("Paramètres statistiques joueurs API-Football invalides.")
    result = _request_detail("players", {
        "league": str(int(league_id)), "season": str(int(season)), "page": str(int(page))
    })
    return [x for x in result["items"] if isinstance(x, dict)], {
        "source": "API-Football", "league_id": int(league_id), "season": int(season),
        "page": int(page), "daily_quota_remaining": result.get("daily_quota_remaining"),
        "requests_today": result.get("requests_today"), "results": result.get("results"),
        "paging": result.get("paging"),
    }


def search_player_leagues(
    search: str | None = None,
    *,
    league_id: int | None = None,
    country: str | None = None,
    season: int | None = None,
    current: bool | None = None,
    league_type: str | None = None,
) -> tuple[list[dict], dict]:
    """Recherche des compétitions avec les filtres officiels API-Football."""
    params: dict[str, str] = {}

    value = str(search or "").strip()
    if search is not None:
        if len(value) < 2 or len(value) > 80:
            raise ApiFootballError(
                "La recherche de compétition doit contenir entre 2 et 80 caractères."
            )
        params["search"] = value

    if league_id is not None:
        try:
            parsed_id = int(league_id)
        except (TypeError, ValueError):
            raise ApiFootballError("Identifiant de compétition invalide.")
        if parsed_id < 1:
            raise ApiFootballError("Identifiant de compétition invalide.")
        params["id"] = str(parsed_id)

    country_value = str(country or "").strip()
    if country is not None:
        if len(country_value) < 2 or len(country_value) > 80:
            raise ApiFootballError("Nom de pays invalide.")
        params["country"] = country_value

    if season is not None:
        try:
            parsed_season = int(season)
        except (TypeError, ValueError):
            raise ApiFootballError("Saison invalide.")
        if parsed_season < 2000 or parsed_season > 2100:
            raise ApiFootballError("Saison invalide.")
        params["season"] = str(parsed_season)

    if current is not None:
        params["current"] = "true" if current else "false"

    type_value = str(league_type or "").strip()
    if league_type is not None:
        if not type_value or len(type_value) > 20:
            raise ApiFootballError("Type de compétition invalide.")
        params["type"] = type_value

    if not params:
        raise ApiFootballError(
            "Indique au moins un filtre : search, id, country, season, current ou type."
        )

    result = _request_detail("leagues", params)
    return [x for x in result["items"] if isinstance(x, dict)], {
        "source": "API-Football",
        "search": value or None,
        "league_id": league_id,
        "country": country_value or None,
        "season": season,
        "current": current,
        "type": type_value or None,
        "filters_sent": params,
        "daily_quota_remaining": result.get("daily_quota_remaining"),
        "requests_today": result.get("requests_today"),
        "results": result.get("results"),
        "paging": result.get("paging"),
    }
