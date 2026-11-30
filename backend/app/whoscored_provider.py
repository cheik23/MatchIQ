"""Optional WhoScored data provider via API.SH.

This module deliberately does not scrape whoscored.com directly. It calls the
documented API.SH public-data connector, requires explicit opt-in, and enforces
a persistent monthly credit budget in a separate SQLite ledger. It never writes
to MatchIQ's primary database or imports provider responses automatically.

Environment:
    MATCHIQ_WHOSCORED_ENABLED=false
    MATCHIQ_WHOSCORED_API_KEY=
    MATCHIQ_WHOSCORED_MONTHLY_CREDITS=0
    MATCHIQ_WHOSCORED_LEDGER_PATH=~/.matchiq-state/whoscored-usage.sqlite3
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from typing import Any, Callable
import uuid

import httpx


SOURCE_NAME = "whoscored_api_sh"
SOURCE_URL = "https://api.sh/whoscored-api"
API_BASE_URL = "https://api.api.sh/whoscored/v1"
DEFAULT_TIMEOUT_SECONDS = 30.0

ENDPOINTS: dict[str, str] = {
    "regions": "regions",
    "tournament": "tournament",
    "livescores": "livescores",
    "fixtures": "fixtures",
    "match": "match",
    "player-stats": "player-stats",
    "team-stats": "team-stats",
    "player": "player",
    "team": "team",
}

COMMON_PARAMS = {"fresh", "raw", "fields"}
ENDPOINT_PARAMS: dict[str, set[str]] = {
    "regions": set(),
    "tournament": {"region_id", "tournament_id", "url"},
    "livescores": {"date", "tournament_id"},
    "fixtures": {"stage_id", "month"},
    "match": {"id", "events"},
    "player-stats": {
        "stage_id", "team_id", "player_id", "match_id", "category",
        "subcategory", "accumulation", "field", "sort", "order",
        "position", "min_apps", "current", "page", "limit",
    },
    "team-stats": {
        "stage_id", "team_id", "category", "field", "accumulation", "sort",
    },
    "player": {"id"},
    "team": {"id"},
}

REQUIRED_PARAMS: dict[str, set[str]] = {
    "fixtures": {"stage_id"},
    "match": {"id"},
    "player": {"id"},
    "team": {"id"},
}


class WhoScoredProviderError(RuntimeError):
    """Provider, configuration, response or budget error."""


class WhoScoredDisabledError(WhoScoredProviderError):
    """The provider has not been explicitly enabled."""


class WhoScoredBudgetExceeded(WhoScoredProviderError):
    """A request would exceed the configured monthly credit ceiling."""


class WhoScoredResponseError(WhoScoredProviderError):
    """The provider returned an HTTP or JSON error."""


class CreditLedger:
    """Atomic, persistent monthly credit accounting isolated from MatchIQ DB."""

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = Path(path).expanduser()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=10)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS whoscored_credit_ledger (
                    reservation_id TEXT PRIMARY KEY,
                    month_utc TEXT NOT NULL,
                    credits INTEGER NOT NULL CHECK (credits >= 0),
                    status TEXT NOT NULL CHECK (status IN ('reserved', 'used')),
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_whoscored_ledger_month "
                "ON whoscored_credit_ledger(month_utc, status)"
            )
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def reserve(self, monthly_budget: int) -> str:
        if monthly_budget <= 0:
            raise WhoScoredBudgetExceeded(
                "Budget WhoScored nul : définis MATCHIQ_WHOSCORED_MONTHLY_CREDITS "
                "à une valeur strictement positive pour autoriser des appels."
            )
        now = self._clock().astimezone(timezone.utc)
        month = now.strftime("%Y-%m")
        reservation_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            used = conn.execute(
                """
                SELECT COALESCE(SUM(credits), 0)
                FROM whoscored_credit_ledger
                WHERE month_utc = ? AND status IN ('reserved', 'used')
                """,
                (month,),
            ).fetchone()[0]
            if int(used) >= monthly_budget:
                raise WhoScoredBudgetExceeded(
                    f"Budget WhoScored atteint pour {month} : "
                    f"{int(used)}/{monthly_budget} crédits réservés ou consommés."
                )
            conn.execute(
                """
                INSERT INTO whoscored_credit_ledger
                    (reservation_id, month_utc, credits, status, created_at)
                VALUES (?, ?, 1, 'reserved', ?)
                """,
                (reservation_id, month, now.isoformat()),
            )
        return reservation_id

    def finalize(self, reservation_id: str, credits_used: int) -> None:
        credits = max(0, min(int(credits_used), 100))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT month_utc FROM whoscored_credit_ledger "
                "WHERE reservation_id = ? AND status = 'reserved'",
                (reservation_id,),
            ).fetchone()
            if row is None:
                return
            if credits == 0:
                conn.execute(
                    "DELETE FROM whoscored_credit_ledger WHERE reservation_id = ?",
                    (reservation_id,),
                )
            else:
                conn.execute(
                    """
                    UPDATE whoscored_credit_ledger
                    SET credits = ?, status = 'used'
                    WHERE reservation_id = ?
                    """,
                    (credits, reservation_id),
                )

    def release(self, reservation_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM whoscored_credit_ledger WHERE reservation_id = ? "
                "AND status = 'reserved'",
                (reservation_id,),
            )

    def used_this_month(self) -> int:
        month = self._clock().astimezone(timezone.utc).strftime("%Y-%m")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(credits), 0)
                FROM whoscored_credit_ledger
                WHERE month_utc = ? AND status = 'used'
                """,
                (month,),
            ).fetchone()
        return int(row[0])


@dataclass(frozen=True)
class WhoScoredConfig:
    enabled: bool = False
    api_key: str | None = None
    monthly_credit_budget: int = 0
    ledger_path: str | Path | None = None
    base_url: str = API_BASE_URL
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls) -> "WhoScoredConfig":
        enabled = os.getenv("MATCHIQ_WHOSCORED_ENABLED", "false").strip().lower() in {
            "1", "true", "yes", "on",
        }
        try:
            budget = int(os.getenv("MATCHIQ_WHOSCORED_MONTHLY_CREDITS", "0"))
        except ValueError as exc:
            raise ValueError(
                "MATCHIQ_WHOSCORED_MONTHLY_CREDITS doit être un entier."
            ) from exc
        ledger_path = os.getenv("MATCHIQ_WHOSCORED_LEDGER_PATH") or None
        return cls(
            enabled=enabled,
            api_key=os.getenv("MATCHIQ_WHOSCORED_API_KEY") or None,
            monthly_credit_budget=budget,
            ledger_path=ledger_path,
        )


class WhoScoredClient:
    """Client explicit for the nine documented API.SH WhoScored endpoints."""

    def __init__(
        self,
        config: WhoScoredConfig | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config or WhoScoredConfig.from_env()
        self._transport = transport
        self._http_client: httpx.Client | None = None
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        ledger_path = self.config.ledger_path or (
            Path.home() / ".matchiq-state" / "whoscored-usage.sqlite3"
        )
        self.ledger = CreditLedger(ledger_path, clock=self._clock)

        if self.config.monthly_credit_budget < 0:
            raise ValueError("Le budget mensuel ne peut pas être négatif.")
        if self.config.timeout_seconds <= 0:
            raise ValueError("Le délai HTTP doit être strictement positif.")
        if not self.config.base_url.startswith("https://"):
            raise ValueError("L'URL API WhoScored doit utiliser HTTPS.")
        if self.config.base_url.rstrip("/") != API_BASE_URL:
            raise ValueError("L'URL de base du fournisseur n'est pas autorisée.")
        if self.config.enabled and not self.config.api_key:
            raise ValueError(
                "MATCHIQ_WHOSCORED_ENABLED=true exige MATCHIQ_WHOSCORED_API_KEY."
            )

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    def usage(self) -> dict[str, int | bool]:
        """Returns local usage; does not make a network request."""
        used = self.ledger.used_this_month() if self.ledger.path.exists() else 0
        return {
            "enabled": self.enabled,
            "credits_used_this_month": used,
            "monthly_credit_budget": self.config.monthly_credit_budget,
            "credits_remaining": max(0, self.config.monthly_credit_budget - used),
        }

    @staticmethod
    def _validate_endpoint_params(endpoint: str, params: dict[str, Any]) -> None:
        if endpoint not in ENDPOINTS:
            raise ValueError(f"Endpoint WhoScored non autorisé : {endpoint!r}.")
        allowed = ENDPOINT_PARAMS[endpoint] | COMMON_PARAMS
        unknown = set(params) - allowed
        if unknown:
            raise ValueError(
                f"Paramètres non reconnus pour {endpoint}: {', '.join(sorted(unknown))}."
            )

        missing = REQUIRED_PARAMS.get(endpoint, set()) - {
            key for key, value in params.items() if value is not None
        }
        if missing:
            raise ValueError(
                f"Paramètres obligatoires absents pour {endpoint}: {', '.join(sorted(missing))}."
            )

        if endpoint == "tournament":
            has_url = bool(params.get("url"))
            has_ids = bool(params.get("region_id") and params.get("tournament_id"))
            if not (has_url or has_ids):
                raise ValueError(
                    "tournament exige region_id + tournament_id, ou une URL WhoScored."
                )
            if has_url:
                from urllib.parse import urlparse
                parsed = urlparse(str(params["url"]))
                if parsed.scheme != "https" or parsed.hostname not in {
                    "whoscored.com", "www.whoscored.com"
                }:
                    raise ValueError("url doit être une URL HTTPS de whoscored.com.")
        if endpoint == "player-stats" and not any(
            params.get(key) for key in ("stage_id", "team_id", "player_id", "match_id")
        ):
            raise ValueError(
                "player-stats exige au moins un filtre stage_id, team_id, player_id ou match_id."
            )
        if endpoint == "team-stats" and not any(
            params.get(key) for key in ("stage_id", "team_id")
        ):
            raise ValueError("team-stats exige stage_id ou team_id.")
        if "page" in params and params["page"] is not None and int(params["page"]) < 1:
            raise ValueError("page doit être supérieur ou égal à 1.")
        if "limit" in params and params["limit"] is not None:
            if not 1 <= int(params["limit"]) <= 100:
                raise ValueError("limit doit être compris entre 1 et 100.")

    def fetch(self, endpoint: str, **params: Any) -> dict[str, Any]:
        """Call one allow-listed endpoint and preserve its complete JSON response.

        Each documented endpoint currently costs one API.SH credit. No retry is
        performed automatically: the caller remains in control of every credit.
        """
        self._validate_endpoint_params(endpoint, params)
        if not self.config.enabled:
            raise WhoScoredDisabledError(
                "Collecteur WhoScored désactivé. Active explicitement "
                "MATCHIQ_WHOSCORED_ENABLED=true après configuration de la clé."
            )
        if not self.config.api_key:
            raise WhoScoredProviderError("Clé API.SH absente.")
        if self.config.monthly_credit_budget <= 0:
            raise WhoScoredBudgetExceeded(
                "Aucun crédit autorisé : le budget mensuel est nul par défaut."
            )

        clean_params = {key: value for key, value in params.items() if value is not None}
        reservation_id = self.ledger.reserve(self.config.monthly_credit_budget)
        requested_at = self._clock().astimezone(timezone.utc).isoformat()
        url = f"{self.config.base_url.rstrip('/')}/{ENDPOINTS[endpoint]}"

        try:
            if self._http_client is None:
                self._http_client = httpx.Client(
                    timeout=self.config.timeout_seconds,
                    follow_redirects=False,
                    transport=self._transport,
                    headers={
                        "x-api-key": str(self.config.api_key),
                        "Accept": "application/json",
                        "User-Agent": "MatchIQ/4.0 (optional data connector)",
                    },
                )
            response = self._http_client.get(url, params=clean_params)

            if response.status_code >= 400:
                raise WhoScoredResponseError(
                    f"API.SH WhoScored a répondu HTTP {response.status_code} "
                    f"sur l'endpoint {endpoint}. Aucun nouvel essai automatique."
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise WhoScoredResponseError(
                    f"Réponse JSON invalide de l'endpoint {endpoint}."
                ) from exc
            if not isinstance(payload, dict):
                raise WhoScoredResponseError(
                    f"Format de réponse inattendu pour l'endpoint {endpoint}."
                )
            if payload.get("success") is False:
                raise WhoScoredResponseError(
                    f"API.SH signale un échec sur l'endpoint {endpoint}."
                )

            raw_credits = payload.get("credits_used", 1)
            try:
                credits_used = int(raw_credits)
            except (TypeError, ValueError):
                credits_used = 1
            if credits_used < 0:
                credits_used = 1
            self.ledger.finalize(reservation_id, credits_used)

            return {
                "source": SOURCE_NAME,
                "source_url": SOURCE_URL,
                "endpoint": endpoint,
                "requested_at": requested_at,
                "fetched_at": payload.get("fetched_at"),
                "cached": bool(payload.get("cached", False)),
                "credits_used": credits_used,
                "data": payload,
            }
        except (httpx.HTTPError, WhoScoredProviderError):
            self.ledger.release(reservation_id)
            raise
        except Exception:
            self.ledger.release(reservation_id)
            raise

    def fetch_regions(self, **params: Any) -> dict[str, Any]:
        return self.fetch("regions", **params)

    def fetch_tournament(self, **params: Any) -> dict[str, Any]:
        return self.fetch("tournament", **params)

    def fetch_livescores(self, **params: Any) -> dict[str, Any]:
        return self.fetch("livescores", **params)

    def fetch_fixtures(self, **params: Any) -> dict[str, Any]:
        return self.fetch("fixtures", **params)

    def fetch_match(self, **params: Any) -> dict[str, Any]:
        return self.fetch("match", **params)

    def fetch_player_stats(self, **params: Any) -> dict[str, Any]:
        return self.fetch("player-stats", **params)

    def fetch_team_stats(self, **params: Any) -> dict[str, Any]:
        return self.fetch("team-stats", **params)

    def fetch_player(self, **params: Any) -> dict[str, Any]:
        return self.fetch("player", **params)

    def fetch_team(self, **params: Any) -> dict[str, Any]:
        return self.fetch("team", **params)

    def close(self) -> None:
        """Close the reusable HTTP session without exposing credentials."""
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def __enter__(self) -> "WhoScoredClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def fetch_all_player_stats_pages(
        self,
        *,
        max_pages: int = 20,
        **params: Any,
    ) -> list[dict[str, Any]]:
        """Fetch player-stat pages using API.SH's documented next_page cursor.

        Every page is a separate credit. max_pages must be explicitly bounded.
        The method stops when next_page is null/missing or when the cap is met.
        """
        if not 1 <= int(max_pages) <= 100:
            raise ValueError("max_pages doit être compris entre 1 et 100.")
        results: list[dict[str, Any]] = []
        page = int(params.pop("page", 1))
        if page < 1:
            raise ValueError("page doit être supérieur ou égal à 1.")

        for _ in range(max_pages):
            result = self.fetch_player_stats(page=page, **params)
            results.append(result)
            next_page = result["data"].get("next_page")
            if next_page is None:
                break
            try:
                next_page_int = int(next_page)
            except (TypeError, ValueError):
                break
            if next_page_int <= page:
                break
            page = next_page_int
        return results


def create_whoscored_client() -> WhoScoredClient:
    """Build the optional client from environment variables."""
    return WhoScoredClient(WhoScoredConfig.from_env())
