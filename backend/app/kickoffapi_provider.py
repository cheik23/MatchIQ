from __future__ import annotations

"""Client KickoffAPI v2. La clé reste exclusivement côté serveur."""

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

BASE_URL = "https://api.kickoffapi.com/api/v2"
KEY_PATH = Path.home() / ".config" / "matchiq" / "kickoffapi_key"
TIMEOUT = 18.0
# Plan gratuit documenté : 100 requêtes/jour. MatchIQ en réserve 20 pour
# les appels de diagnostic/évolutions manuels et plafonne ses appels à 80/jour.
LOCAL_DAILY_LIMIT = 80
MIN_REQUEST_INTERVAL_SECONDS = 2.1
USAGE_DIR = Path.home() / ".cache" / "matchiq" / "kickoffapi"
_USAGE_LOCK = threading.Lock()


class KickoffAPIError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _api_key() -> str:
    value = os.environ.get("KICKOFF_API_KEY", "").strip()
    if value:
        return value
    try:
        value = KEY_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not value:
        raise KickoffAPIError(
            "Clé KickoffAPI absente. Configure KICKOFF_API_KEY ou "
            "~/.config/matchiq/kickoffapi_key."
        )
    return value


def is_configured() -> bool:
    try:
        return bool(_api_key())
    except KickoffAPIError:
        return False


def local_usage_status() -> dict:
    """État local du plafond sans consommer de requête KickoffAPI."""
    day = datetime.now(timezone.utc).date().isoformat()
    path = USAGE_DIR / f"usage_{day}.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("date") != day:
            state = {}
    except (OSError, ValueError, TypeError):
        state = {}
    used = max(0, int(state.get("requests", 0) or 0))
    return {
        "utc_day": day,
        "requests_used_by_matchiq": used,
        "local_daily_limit": LOCAL_DAILY_LIMIT,
        "requests_remaining_for_matchiq": max(0, LOCAL_DAILY_LIMIT - used),
        "provider_free_daily_limit_documented": 100,
        "reserve_kept_by_matchiq": 20,
    }


def _claim_local_request() -> dict:
    """Réserve une requête avant le réseau, sans dépasser le plafond MatchIQ."""
    day = datetime.now(timezone.utc).date().isoformat()
    path = USAGE_DIR / f"usage_{day}.json"
    with _USAGE_LOCK:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if state.get("date") != day:
                state = {}
        except (OSError, ValueError, TypeError):
            state = {}
        count = int(state.get("requests", 0))
        if count >= LOCAL_DAILY_LIMIT:
            raise KickoffAPIError(
                f"Plafond local KickoffAPI atteint ({LOCAL_DAILY_LIMIT} requêtes/jour ; 20 conservées en réserve).",
                status_code=429, code="MATCHIQ_LOCAL_DAILY_LIMIT",
            )
        last = float(state.get("last_request_at", 0) or 0)
        wait = MIN_REQUEST_INTERVAL_SECONDS - (time.time() - last)
        if wait > 0:
            time.sleep(wait)
        now = time.time()
        new_state = {"date": day, "requests": count + 1, "last_request_at": now}
        USAGE_DIR.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(new_state), encoding="utf-8")
        os.replace(temporary, path)
        return {"local_requests_today": count + 1, "local_daily_limit": LOCAL_DAILY_LIMIT}


def request(endpoint: str, params: dict[str, Any] | None = None) -> tuple[dict, dict]:
    if not endpoint or endpoint.startswith("/") or ".." in endpoint:
        raise KickoffAPIError("Endpoint KickoffAPI invalide.")
    token = _api_key()  # Ne réserve aucune requête si la clé est absente.
    local_quota = _claim_local_request()
    url = f"{BASE_URL}/{endpoint.lstrip('/')}"
    try:
        response = httpx.get(
            url,
            params=params or {},
            headers={"x-api-key": token, "Accept": "application/json", "User-Agent": "MatchIQ/1.0"},
            timeout=TIMEOUT,
        )
    except httpx.TimeoutException as exc:
        raise KickoffAPIError("Délai dépassé pendant l'appel KickoffAPI.") from exc
    except httpx.HTTPError as exc:
        raise KickoffAPIError(f"Connexion KickoffAPI impossible ({type(exc).__name__}).") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise KickoffAPIError("KickoffAPI a renvoyé un JSON invalide.", status_code=response.status_code) from exc

    if response.status_code >= 400:
        body = payload if isinstance(payload, dict) else {}
        code = str(body.get("code") or "") or None
        # Ne jamais exposer la clé, l'URL complète ou les headers sensibles.
        message = str(body.get("error") or body.get("message") or f"HTTP {response.status_code}")[:240]
        raise KickoffAPIError(
            f"KickoffAPI HTTP {response.status_code}: {message}",
            status_code=response.status_code,
            code=code,
        )
    if not isinstance(payload, dict):
        raise KickoffAPIError("Format de réponse KickoffAPI inattendu.")
    if payload.get("error"):
        raise KickoffAPIError(str(payload.get("error"))[:240], status_code=response.status_code, code=payload.get("code"))

    metadata = {
        "http_status": response.status_code,
        "request_id": response.headers.get("X-Request-Id"),
        "rate_limit_minute_remaining": _int_header(response.headers.get("X-RateLimit-Remaining")),
        "rate_limit_daily_remaining": _int_header(response.headers.get("X-RateLimit-Daily-Remaining")),
        "rate_limit_daily_limit": _int_header(response.headers.get("X-RateLimit-Daily-Limit")),
        "source": (payload.get("meta") or {}).get("source") if isinstance(payload.get("meta"), dict) else None,
        **local_quota,
    }
    return payload, metadata


def _int_header(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def fetch_fixtures(
    start_date: str,
    end_date: str,
    *,
    paginate: bool = False,
    max_pages: int = 20,
) -> tuple[list[dict], dict]:
    """Récupère les fixtures. Pagination activable explicitement."""
    if not paginate:
        payload, meta = request(
            "fixtures",
            {"from": start_date, "to": end_date, "limit": 2000},
        )
        data = payload.get("data")
        if not isinstance(data, list):
            raise KickoffAPIError(
                "La réponse /fixtures ne contient pas de liste data."
            )
        return (
            [x for x in data if isinstance(x, dict)],
            {**meta, "api_meta": payload.get("meta") or {}},
        )

    if (
        isinstance(max_pages, bool)
        or not isinstance(max_pages, int)
        or not 1 <= max_pages <= 20
    ):
        raise ValueError("max_pages doit être compris entre 1 et 20.")

    fixtures: list[dict] = []
    seen_ids: set[str] = set()
    seen_cursors: set[str] = set()
    sources: set[str] = set()

    cursor = None
    requests_used = 0
    last_request_meta: dict = {}
    last_page_meta: dict = {}
    quota_limited = False
    pagination_error = None

    for _ in range(max_pages):
        params = {
            "from": start_date,
            "to": end_date,
            "limit": 2000,
        }
        if cursor is not None:
            params["cursor"] = cursor

        try:
            payload, request_meta = request("fixtures", params)
        except KickoffAPIError as exc:
            if getattr(exc, "code", None) == "MATCHIQ_LOCAL_DAILY_LIMIT":
                quota_limited = True
                pagination_error = str(exc)[:240]
                break
            raise

        requests_used += 1
        last_request_meta = request_meta

        data = payload.get("data")
        if not isinstance(data, list):
            raise KickoffAPIError(
                "La réponse /fixtures ne contient pas de liste data."
            )

        page_meta = payload.get("meta")
        last_page_meta = page_meta if isinstance(page_meta, dict) else {}

        source = last_page_meta.get("source")
        if source:
            sources.add(str(source))

        # Une page vide termine la pagination.
        if not data:
            cursor = None
            break

        for item in data:
            if not isinstance(item, dict):
                continue

            fixture_id = item.get("id")
            if fixture_id is not None:
                key = str(fixture_id)
                if key in seen_ids:
                    continue
                seen_ids.add(key)

            fixtures.append(item)

        next_cursor = last_page_meta.get("nextCursor")
        if next_cursor is None or next_cursor == "":
            cursor = None
            break

        cursor = str(next_cursor)
        if cursor in seen_cursors:
            raise KickoffAPIError(
                "KickoffAPI a renvoyé un curseur de pagination répétitif."
            )
        seen_cursors.add(cursor)

    pagination_complete = cursor is None and not quota_limited

    if len(sources) == 1:
        combined_source = next(iter(sources))
    elif sources:
        combined_source = "mixed"
    else:
        combined_source = last_page_meta.get("source")

    combined_api_meta = {
        **last_page_meta,
        "source": combined_source,
        "nextCursor": None if pagination_complete else cursor,
    }

    metadata = {
        **last_request_meta,
        "api_requests_used": requests_used,
        "pages_fetched": requests_used,
        "pagination_complete": pagination_complete,
        "next_cursor": None if pagination_complete else cursor,
        "quota_limited": quota_limited,
        "pagination_error": pagination_error,
        "api_meta": combined_api_meta,
    }

    return fixtures, metadata


def fetch_lineups(fixture_id: str) -> tuple[list[dict], dict]:
    """Récupère les compositions officielles d'une fixture KickoffAPI v2."""
    fixture_key = str(fixture_id or "").strip()
    if not fixture_key:
        raise KickoffAPIError("Identifiant fixture manquant pour les compositions.")

    endpoint = f"fixtures/{quote(fixture_key, safe='')}/lineups"
    payload, meta = request(endpoint)
    data = payload.get("data")
    if not isinstance(data, list):
        raise KickoffAPIError("La réponse compositions KickoffAPI est invalide.")

    return (
        [row for row in data if isinstance(row, dict)],
        {**meta, "fixture_id": fixture_key, "api_meta": payload.get("meta") or {}},
    )


def fetch_team_statistics(fixture_id: str) -> tuple[list[dict], dict]:
    """Récupère les statistiques des deux équipes d'une fixture KickoffAPI v2."""
    fixture_key = str(fixture_id or "").strip()
    if not fixture_key:
        raise KickoffAPIError("Identifiant fixture manquant pour les statistiques.")

    endpoint = f"fixtures/{quote(fixture_key, safe='')}/statistics"
    payload, meta = request(endpoint)
    data = payload.get("data")
    if not isinstance(data, list):
        raise KickoffAPIError("La réponse statistiques équipes KickoffAPI est invalide.")

    return (
        [row for row in data if isinstance(row, dict)],
        {**meta, "fixture_id": fixture_key, "api_meta": payload.get("meta") or {}},
    )


def fetch_player_statistics(fixture_id: str) -> tuple[list[dict], dict]:
    payload, meta = request(f"fixtures/{quote(str(fixture_id), safe='')}/players")
    data = payload.get("data")
    if not isinstance(data, list):
        raise KickoffAPIError("La réponse statistiques joueurs KickoffAPI est invalide.")
    return [x for x in data if isinstance(x, dict)], {**meta, "api_meta": payload.get("meta") or {}}


def fetch_sidelined(team_id: str) -> tuple[list[dict], dict]:
    # La documentation v2 accepte un ID natif tm_… pour le filtre team.
    payload, meta = request("sidelined", {"team": str(team_id), "limit": 200})
    data = payload.get("data")
    if not isinstance(data, list):
        raise KickoffAPIError("La réponse absences KickoffAPI est invalide.")
    return [x for x in data if isinstance(x, dict)], {**meta, "api_meta": payload.get("meta") or {}}


def account_status() -> tuple[dict, dict]:
    payload, meta = request("account/status")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise KickoffAPIError("La réponse de quota KickoffAPI est invalide.")
    return data, {**meta, "api_meta": payload.get("meta") or {}}
