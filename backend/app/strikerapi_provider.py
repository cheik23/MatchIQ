from __future__ import annotations

"""Client REST StrikerAPI pour MatchIQ.

Les appels réseau ne sont exécutés que lors d'un appel explicite.
Les clés API ne sont jamais journalisées.
"""

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_URL = "https://mcp.strikerapi.com/v1"
KEY_PATH = Path.home() / ".config" / "matchiq" / "strikerapi_key"


class StrikerAPIError(RuntimeError):
    """Erreur StrikerAPI avec métadonnées de réponse éventuelles."""

    def __init__(self, message: str, *, metadata: dict[str, Any] | None = None):
        super().__init__(message)
        self.metadata = dict(metadata or {})


ALLOWED_TOOLS = frozenset({
    "list_teams",
    "list_games",
    "get_schedule",
    "get_game",
    "get_lineups",
    "get_standings",
    "get_ratings",
    "get_head_to_head",
    "search_players",
    "get_player",
    "get_player_games",
    "get_leaders",
    "get_team_stats",
    "get_events",
    "get_shot_map",
    "get_odds",
    "get_line_movement",
    "get_player_props",
    "get_prop_history",
})

_BASE_COSTS = {
    "list_teams": 1,
    "search_players": 1,
    "list_games": 2,
    "get_schedule": 2,
    "get_standings": 2,
    "get_ratings": 2,
    "get_head_to_head": 2,
    "get_game": 5,
    "get_lineups": 5,
    "get_player": 5,
    "get_player_games": 5,
    "get_leaders": 5,
    "get_team_stats": 5,
    "get_odds": 5,
    "get_events": 10,
    "get_shot_map": 10,
    "get_player_props": 10,
    "get_prop_history": 10,
    "get_line_movement": 10,
}


def _api_key() -> str:
    for name in ("STRIKERAPI_API_KEY", "STRIKERAPI_KEY", "STRIKER_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value

    try:
        value = KEY_PATH.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise StrikerAPIError(
            "Clé StrikerAPI absente ou illisible. "
            "Configure ~/.config/matchiq/strikerapi_key."
        ) from exc

    if not value:
        raise StrikerAPIError("La clé StrikerAPI est vide.")

    return value


def is_configured() -> bool:
    try:
        return bool(_api_key())
    except StrikerAPIError:
        return False


def estimated_credits(tool: str, params: dict[str, Any] | None = None) -> int:
    if tool not in ALLOWED_TOOLS:
        raise StrikerAPIError("Endpoint StrikerAPI non autorisé.")

    params = params or {}

    # La documentation StrikerAPI indique 10 crédits pour une journée
    # de cotes, contre 5 pour un match.
    if tool == "get_odds" and params.get("date"):
        return 10

    return _BASE_COSTS[tool]


def _error_message(raw: str) -> str:
    try:
        data = json.loads(raw)
        for key in ("detail", "message", "error", "errors"):
            if data.get(key):
                value = data[key]
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False)
                return str(value)[:300]
    except (ValueError, AttributeError):
        pass

    return "Réponse d'erreur du fournisseur."


def _response_metadata(headers: Any, status: int | None) -> dict[str, Any]:
    """Extrait les en-têtes utiles sans conserver la réponse ni la clé API."""
    def read_int_header(name: str) -> int | None:
        try:
            value = next((v for k, v in headers.items() if str(k).lower() == name.lower()), None) if headers is not None else None
            return int(value) if value is not None else None
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None

    return {
        "http_status": status,
        "credits_used": read_int_header("x-credits-used"),
        "credits_remaining": read_int_header("x-credits-remaining"),
    }


def call_tool(
    tool: str,
    params: dict[str, Any] | None = None,
    timeout: int = 25,
) -> tuple[Any, dict[str, Any]]:
    """Appelle un endpoint documenté et retourne données + métadonnées.

    En cas d'erreur HTTP, les en-têtes de crédits sont conservés afin que le
    budget local puisse réconcilier le débit réel lorsqu'il est communiqué.
    """
    if tool not in ALLOWED_TOOLS:
        raise StrikerAPIError("Endpoint StrikerAPI non autorisé.")

    if not isinstance(params or {}, dict):
        raise StrikerAPIError("Les paramètres doivent être un objet JSON.")

    body = json.dumps(params or {}).encode("utf-8")
    request = urllib.request.Request(
        f"{BASE_URL}/{tool}",
        data=body,
        headers={
            "x-api-key": _api_key(),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "MatchIQ/1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
            status = int(getattr(response, "status", 200))
            metadata = _response_metadata(response.headers, status)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        metadata = _response_metadata(exc.headers, int(exc.code))
        if exc.code == 401:
            message = "StrikerAPI refuse la clé (HTTP 401)."
        elif exc.code == 403:
            message = "StrikerAPI refuse l'accès (HTTP 403)."
        elif exc.code == 429:
            message = "Limite ou quota StrikerAPI atteint (HTTP 429)."
        else:
            message = f"Erreur StrikerAPI HTTP {exc.code}: {_error_message(raw)}"
        raise StrikerAPIError(message, metadata=metadata) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StrikerAPIError(
            f"Connexion StrikerAPI impossible ({type(exc).__name__})."
        ) from exc

    if status < 200 or status >= 300:
        raise StrikerAPIError(
            f"Réponse StrikerAPI HTTP {status}.", metadata=metadata
        )

    try:
        envelope = json.loads(raw)
    except ValueError as exc:
        raise StrikerAPIError(
            "Réponse StrikerAPI non JSON.", metadata=metadata
        ) from exc

    if isinstance(envelope, dict) and (
        envelope.get("error") or envelope.get("errors")
    ):
        raise StrikerAPIError(
            _error_message(json.dumps(envelope)), metadata=metadata
        )

    # La réponse réelle observée par MatchIQ est enveloppée sous {"data": ...}.
    payload = envelope
    if (
        isinstance(envelope, dict)
        and isinstance(envelope.get("data"), (dict, list))
    ):
        payload = envelope["data"]

    if isinstance(payload, dict) and (
        payload.get("error") or payload.get("errors")
    ):
        raise StrikerAPIError(
            _error_message(json.dumps(payload)), metadata=metadata
        )

    return payload, metadata
