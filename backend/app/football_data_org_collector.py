"""Collecteur football-data.org v4 pour le calendrier et les scores de saison.

Le plan gratuit couvre les sept championnats ciblés, mais les scores sont
retardés et les données de match avancées ne sont pas incluses. Le jeton est
lu uniquement depuis FOOTBALL_DATA_TOKEN et n'est jamais écrit dans le staging.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import time
from typing import Any

import httpx

from backend.app.collection_engine import Observation, StagingStore


BASE_URL = "https://api.football-data.org/v4"
SOURCE = "football_data_org"
LICENSE_ID = "FOOTBALL_DATA_ORG_API_FREE_TIER_TERMS_REVIEW_REQUIRED"
ATTRIBUTION = (
    "Source: football-data.org (https://www.football-data.org/), API v4. "
    "Free-tier scores are delayed; respect the account plan and upstream terms."
)
# These seven codes are listed in the provider's Free Tier coverage.
TOP_SEVEN_CODES: tuple[str, ...] = ("PL", "PD", "BL1", "SA", "FL1", "DED", "PPL")
COMPETITION_NAMES: dict[str, str] = {
    "PL": "Premier League",
    "PD": "La Liga",
    "BL1": "Bundesliga",
    "SA": "Serie A",
    "FL1": "Ligue 1",
    "DED": "Eredivisie",
    "PPL": "Primeira Liga",
}


class FootballDataOrgError(RuntimeError):
    """Transport, permissions, rate-limit or payload error."""


@dataclass(frozen=True)
class FootballDataOrgReport:
    run_id: str
    competition_code: str
    competition_name: str
    season_id: int | None
    match_count: int
    observations_inserted: int
    observations_duplicated: int
    standings_included: bool
    staging_path: str


class FootballDataOrgClient:
    """Client v4 à cadence prudente : 10 appels/minute maximum sur le plan gratuit."""

    def __init__(
        self,
        token: str | None = None,
        *,
        timeout_seconds: float = 25.0,
        min_interval_seconds: float = 6.1,
        transport: httpx.BaseTransport | None = None,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        resolved_token = (token or os.getenv("FOOTBALL_DATA_TOKEN", "")).strip()
        if not resolved_token:
            raise ValueError(
                "FOOTBALL_DATA_TOKEN absent. Crée un jeton gratuit et "
                "définis-le dans l'environnement sans le publier."
            )
        if timeout_seconds <= 0 or min_interval_seconds < 6.0:
            raise ValueError(
                "Timeout invalide ou cadence trop rapide pour la limite gratuite "
                "de 10 requêtes/minute."
            )
        self.timeout_seconds = timeout_seconds
        self.min_interval_seconds = min_interval_seconds
        self._clock = clock
        self._sleep = sleep
        self._last_request_at: float | None = None
        self._client = httpx.Client(
            base_url=BASE_URL,
            timeout=timeout_seconds,
            follow_redirects=True,
            transport=transport,
            headers={
                "X-Auth-Token": resolved_token,
                "User-Agent": "MatchIQ/4.0 (football data research)",
                "Accept": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "FootballDataOrgClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get_json(self, path: str) -> dict[str, Any]:
        now = self._clock()
        if self._last_request_at is not None:
            wait = self.min_interval_seconds - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
        # Count failed calls too, so an error cannot trigger a rapid retry.
        self._last_request_at = self._clock()
        try:
            response = self._client.get(path)
            if response.status_code == 429:
                raise FootballDataOrgError(
                    "football-data.org a renvoyé HTTP 429; arrêt sans retry."
                )
            if response.status_code in {401, 403}:
                raise FootballDataOrgError(
                    "Accès refusé (HTTP "
                    f"{response.status_code}); vérifie le jeton et les droits du plan."
                )
            response.raise_for_status()
            payload = response.json()
        except FootballDataOrgError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise FootballDataOrgError(
                f"Échec API football-data.org sur {path}: {type(exc).__name__}"
            ) from exc
        if not isinstance(payload, dict):
            raise FootballDataOrgError(f"Réponse JSON inattendue sur {path}.")
        return payload

    @staticmethod
    def validate_competition_code(code: str) -> str:
        value = str(code or "").strip().upper()
        if value not in COMPETITION_NAMES:
            raise ValueError(
                "Compétition non prise en charge : " + ", ".join(TOP_SEVEN_CODES)
            )
        return value

    def fetch_matches(self, competition_code: str) -> dict[str, Any]:
        code = self.validate_competition_code(competition_code)
        payload = self._get_json(f"/competitions/{code}/matches")
        matches = payload.get("matches")
        if not isinstance(matches, list) or any(
            not isinstance(match, dict) for match in matches
        ):
            raise FootballDataOrgError(
                f"Liste de matchs absente ou invalide pour {code}."
            )
        return payload

    def fetch_standings(self, competition_code: str) -> dict[str, Any]:
        code = self.validate_competition_code(competition_code)
        payload = self._get_json(f"/competitions/{code}/standings")
        standings = payload.get("standings")
        if not isinstance(standings, list):
            raise FootballDataOrgError(
                f"Classement absent ou invalide pour {code}."
            )
        return payload


def collect_competition(
    client: FootballDataOrgClient,
    store: StagingStore,
    *,
    competition_code: str,
    include_standings: bool = True,
) -> FootballDataOrgReport:
    """Capture les matchs de la saison courante et, si demandé, le classement.

    Les observations sont versionnées par empreinte de payload : un score ou
    une date modifiés créent une nouvelle version sans supprimer l'ancienne.
    """
    code = client.validate_competition_code(competition_code)
    matches_url = f"{BASE_URL}/competitions/{code}/matches"
    run_id = store.start_run(
        source=SOURCE,
        source_url=matches_url,
        license_id=LICENSE_ID,
        attribution=ATTRIBUTION,
        metadata={
            "competition_code": code,
            "competition_name": COMPETITION_NAMES[code],
            "season_scope": "provider_current_season",
            "scores": "delayed_on_free_tier",
            "standings_included": include_standings,
        },
    )
    try:
        match_response = client.fetch_matches(code)
        matches = match_response["matches"]
        season = match_response.get("season")
        season_id_raw = season.get("id") if isinstance(season, dict) else None
        season_id = int(season_id_raw) if isinstance(season_id_raw, int) else None

        observations: list[Observation] = [
            Observation(
                dataset="competition_seasons",
                external_id=code,
                source_url=matches_url,
                payload={
                    "competition_code": code,
                    "competition": match_response.get("competition"),
                    "season": season,
                    "resultSet": match_response.get("resultSet"),
                },
            )
        ]
        for match in matches:
            match_id = match.get("id")
            if not isinstance(match_id, int) or match_id <= 0:
                raise FootballDataOrgError(
                    f"Match sans identifiant numérique valide pour {code}."
                )
            observations.append(
                Observation(
                    dataset="matches",
                    external_id=f"{code}:{match_id}",
                    source_url=matches_url,
                    payload=match,
                )
            )

        if include_standings:
            standings_url = f"{BASE_URL}/competitions/{code}/standings"
            standings_response = client.fetch_standings(code)
            observations.append(
                Observation(
                    dataset="standings",
                    external_id=code,
                    source_url=standings_url,
                    payload=standings_response,
                )
            )

        counts = store.save_observations(
            run_id,
            source=SOURCE,
            license_id=LICENSE_ID,
            attribution=ATTRIBUTION,
            observations=observations,
        )
        store.finish_run(run_id, status="completed")
    except Exception as exc:
        store.finish_run(
            run_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise

    return FootballDataOrgReport(
        run_id=run_id,
        competition_code=code,
        competition_name=COMPETITION_NAMES[code],
        season_id=season_id,
        match_count=len(matches),
        observations_inserted=counts.inserted,
        observations_duplicated=counts.duplicates,
        standings_included=include_standings,
        staging_path=str(store.path),
    )
