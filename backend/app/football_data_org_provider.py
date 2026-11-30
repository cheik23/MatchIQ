from __future__ import annotations
"""Client football-data.org API v4. Uses a local response cache and never logs tokens."""
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

BASE_URL = "https://api.football-data.org/v4"
USER_AGENT = "MatchIQ-football-data-org/1.0"
CACHE_TTL_SECONDS = 15 * 60
MIN_REQUEST_INTERVAL_SECONDS = 6.15
_last_call = 0.0
_retry_not_before = 0.0
_lock = Lock()

class FootballDataOrgError(RuntimeError):
    pass

class FootballDataOrgConfigurationError(FootballDataOrgError):
    pass


def _api_key() -> str:
    for name in ("FOOTBALL_DATA_API_KEY", "FOOTBALL_DATA_TOKEN", "FOOTBALL_DATA_ORG_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    key_file = Path.home() / ".config" / "matchiq" / "football_data_org_key"
    try:
        value = key_file.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if value:
        return value
    # Read only the supported key names from a project .env; never print the value.
    project_env = Path(__file__).resolve().parents[2] / ".env"
    try:
        for line in project_env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            if name.strip() in {"FOOTBALL_DATA_API_KEY", "FOOTBALL_DATA_TOKEN", "FOOTBALL_DATA_ORG_API_KEY"}:
                value = value.strip().strip("\"'")
                if value:
                    return value
    except OSError:
        pass
    raise FootballDataOrgConfigurationError(
        "Clé football-data.org absente : définis FOOTBALL_DATA_API_KEY ou place-la dans ~/.config/matchiq/football_data_org_key."
    )


def is_configured() -> bool:
    try:
        return bool(_api_key())
    except FootballDataOrgConfigurationError:
        return False


def _cache_file(url: str) -> Path:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return Path.home() / ".cache" / "matchiq" / "football_data_org" / f"{digest}.json"


def _request_json(resource: str, params: dict | None = None, *, ttl_seconds: int = CACHE_TTL_SECONDS) -> dict:
    global _last_call, _retry_not_before
    key = _api_key()
    query = urllib.parse.urlencode(sorted((params or {}).items()))
    url = f"{BASE_URL}/{resource.lstrip('/')}" + (f"?{query}" if query else "")
    cache = _cache_file(url)
    now = time.time()
    try:
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if now - float(cached.get("cached_at", 0)) <= ttl_seconds:
            return cached["payload"]
    except (OSError, ValueError, KeyError, TypeError):
        pass

    request = urllib.request.Request(url, headers={
        "X-Auth-Token": key,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    })
    try:
        with _lock:
            wait_until = _retry_not_before
            if _last_call:
                wait_until = max(wait_until, _last_call + MIN_REQUEST_INTERVAL_SECONDS)
            delay = wait_until - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            _last_call = time.monotonic()
            with urllib.request.urlopen(request, timeout=25) as response:
                body = response.read().decode("utf-8")
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise FootballDataOrgError("Réponse JSON inattendue de football-data.org.")
    except urllib.error.HTTPError as exc:
        retry = exc.headers.get("Retry-After") if exc.headers else None
        if exc.code == 401:
            raise FootballDataOrgConfigurationError("football-data.org refuse le jeton (HTTP 401). Vérifie la clé locale.") from exc
        if exc.code == 403:
            raise FootballDataOrgError("Compétition ou ressource non autorisée par le forfait football-data.org (HTTP 403).") from exc
        if exc.code == 404:
            raise FootballDataOrgError("Ressource football-data.org introuvable (HTTP 404).") from exc
        if exc.code == 429:
            suffix = f" Réessaie après {retry} seconde(s)." if retry else ""
            raise FootballDataOrgError("Quota football-data.org atteint (HTTP 429)." + suffix) from exc
        raise FootballDataOrgError(f"football-data.org répond HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise FootballDataOrgError(f"Connexion à football-data.org impossible ({type(exc).__name__}).") from exc
    except json.JSONDecodeError as exc:
        raise FootballDataOrgError("football-data.org a renvoyé un JSON invalide.") from exc

    cache.parent.mkdir(parents=True, exist_ok=True)
    temp = cache.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps({"cached_at": time.time(), "payload": payload}), encoding="utf-8")
        temp.replace(cache)
    except OSError:
        pass  # Cache failure must not discard a successful API response.
    return payload


def _kickoff(value: object) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def normalize_match(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    match_id = item.get("id")
    home = str((item.get("homeTeam") or {}).get("name") or "").strip()
    away = str((item.get("awayTeam") or {}).get("name") or "").strip()
    kickoff = _kickoff(item.get("utcDate"))
    comp = item.get("competition") or {}
    area = item.get("area") or comp.get("area") or {}
    comp_name = str(comp.get("name") or "Compétition inconnue").strip()
    area_name = str(area.get("name") or "International").strip()
    if not match_id or not home or not away or home.casefold() == away.casefold() or not kickoff:
        return None
    status = str(item.get("status") or "SCHEDULED").upper()
    score_obj = item.get("score") or {}
    full = score_obj.get("fullTime") or {}
    hs = full.get("home")
    aws = full.get("away")
    if status not in {"FINISHED", "AFTER_EXTRA_TIME", "PENALTY_SHOOTOUT"}:
        hs = aws = None
    if not isinstance(hs, int) or hs < 0 or not isinstance(aws, int) or aws < 0:
        hs = aws = None
    return {
        "id": f"football-data-org:{match_id}",
        "external_id": str(match_id),
        "competition_code": str(comp.get("code") or ""),
        "competition": f"{area_name} · {comp_name}",
        "home_team": home,
        "away_team": away,
        "kickoff": kickoff,
        "home_score": hs,
        "away_score": aws,
        "status": status,
        "data_source": "football-data.org",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def fetch_matches(date_from: date, date_to: date) -> dict:
    if date_to < date_from:
        raise ValueError("date_to doit être égale ou postérieure à date_from.")

    span_days = (date_to - date_from).days + 1
    if span_days > 45:
        raise ValueError("La fenêtre football-data.org est limitée à 45 jours.")

    # Le forfait peut refuser une période supérieure à 10 jours.
    # dateTo étant exclusif, chaque requête couvre au maximum 10 dates.
    cursor = date_from
    raw_count = 0
    raw_by_id = {}
    raw_without_id = []

    while cursor <= date_to:
        chunk_end = min(cursor + timedelta(days=9), date_to)
        payload = _request_json(
            "matches",
            {
                "dateFrom": cursor.isoformat(),
                "dateTo": (chunk_end + timedelta(days=1)).isoformat(),
            },
        )

        chunk = payload.get("matches") or []
        if not isinstance(chunk, list):
            raise FootballDataOrgError(
                "La réponse /matches ne contient pas de liste de matchs."
            )

        raw_count += len(chunk)
        for source_match in chunk:
            if isinstance(source_match, dict) and source_match.get("id") is not None:
                raw_by_id[str(source_match["id"])] = source_match
            else:
                raw_without_id.append(source_match)

        cursor = chunk_end + timedelta(days=1)

    # Fusion des lots ; les identifiants présents plusieurs fois sont dédupliqués.
    raw = list(raw_by_id.values()) + raw_without_id
    items = []
    invalid = 0

    for source_match in raw:
        item = normalize_match(source_match)
        if item is None:
            invalid += 1
        else:
            items.append(item)

    return {
        "status": "ok",
        "source": "football-data.org API v4",
        "window_start": date_from.isoformat(),
        "window_end": date_to.isoformat(),
        "raw_matches_received": raw_count,
        "matches": items,
        "invalid_matches_skipped": invalid,
        "competitions": sorted({m["competition"] for m in items}),
        "note": (
            "Couverture limitée aux compétitions autorisées par le compte. "
            "Le forfait gratuit peut avoir des scores retardés."
        ),
    }

def fetch_competitions() -> dict:
    payload = _request_json("competitions", ttl_seconds=6 * 60 * 60)
    items = payload.get("competitions") or []
    if not isinstance(items, list):
        raise FootballDataOrgError("La réponse /competitions ne contient pas de liste.")
    competitions = []
    for item in items:
        if not isinstance(item, dict) or not item.get("code"):
            continue
        area = item.get("area") or {}
        season = item.get("currentSeason") or {}
        competitions.append({
            "code": item["code"], "name": item.get("name"),
            "type": item.get("type"), "area": area.get("name"),
            "area_code": area.get("code"),
            "season_start": season.get("startDate"),
            "season_end": season.get("endDate"),
        })
    return {"status": "ok", "source": "football-data.org API v4", "count": len(competitions), "competitions": competitions}


def fetch_standings(competition_code: str) -> dict:
    code = str(competition_code or "").strip().upper()
    if not code or len(code) > 12 or not code.replace("_", "").isalnum():
        raise ValueError("Code de compétition invalide.")
    return _request_json(f"competitions/{code}/standings", ttl_seconds=30 * 60)
