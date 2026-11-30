"""Collecteur StatsBomb Open Data vers le staging brut MatchIQ.

Le dépôt StatsBomb annonce la disponibilité de certaines compétitions pour les
projets de recherche et l'analyse football. Ce n'est pas une licence commerciale
générale. Le collecteur conserve les données en staging privé et attribue la
source ; toute publication/distribution doit suivre les conditions StatsBomb,
dont l'attribution et l'utilisation du logo demandées par le README.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any

import httpx

from backend.app.collection_engine import Observation, StagingStore


BASE_URL = "https://raw.githubusercontent.com/hudl/open-data/master/data"
SOURCE = "statsbomb_open_data"
SOURCE_URL = "https://github.com/hudl/open-data"
LICENSE_ID = "STATSBOMB-OPEN-DATA-TERMS"
ATTRIBUTION = "Data source: StatsBomb Open Data (https://github.com/hudl/open-data)."
DEFAULT_MIN_INTERVAL_SECONDS = 1.0


class StatsBombOpenDataError(RuntimeError):
    """Transport, response or data-shape error for StatsBomb Open Data."""


class StatsBombFileNotFound(StatsBombOpenDataError):
    """The requested file is not present in the published open-data set."""


@dataclass(frozen=True)
class StatsBombCollectionReport:
    run_id: str
    competition_id: int
    season_id: int
    matches_seen: int
    events_downloaded: int
    lineups_downloaded: int
    three_sixty_downloaded: int
    observations_inserted: int
    observations_duplicated: int
    staging_path: str


def _positive_id(value: int, label: str) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} doit être un entier positif.") from exc
    if result <= 0 or result > 2_000_000_000:
        raise ValueError(f"{label} doit être un entier positif.")
    return result


class StatsBombOpenDataClient:
    """Client du dépôt de fichiers JSON publics, avec débit conservateur."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 25.0,
        min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
        transport: httpx.BaseTransport | None = None,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds doit être positif.")
        if min_interval_seconds < 0.5:
            raise ValueError("min_interval_seconds doit être >= 0.5 seconde.")
        self.timeout_seconds = timeout_seconds
        self.min_interval_seconds = min_interval_seconds
        self._clock = clock
        self._sleep = sleep
        self._last_request_at: float | None = None
        self._cache: dict[str, Any] = {}
        self._client = httpx.Client(
            base_url=BASE_URL + "/",
            timeout=timeout_seconds,
            follow_redirects=False,
            transport=transport,
            headers={
                "User-Agent": "MatchIQ/4.0 (football analytics research)",
                "Accept": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "StatsBombOpenDataClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _fetch_json(self, path: str, *, optional: bool = False) -> Any:
        if path.startswith("/") or ".." in path.split("/"):
            raise ValueError("Chemin de fichier StatsBomb invalide.")
        if path in self._cache:
            return self._cache[path]

        now = self._clock()
        if self._last_request_at is not None:
            wait = self.min_interval_seconds - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
        self._last_request_at = self._clock()

        try:
            response = self._client.get(path)
            if response.status_code == 404:
                if optional:
                    return None
                raise StatsBombFileNotFound(f"Fichier absent de StatsBomb Open Data : {path}")
            if response.status_code == 429:
                raise StatsBombOpenDataError(
                    "GitHub Raw a renvoyé HTTP 429. Collecte interrompue sans retry."
                )
            response.raise_for_status()
            payload = response.json()
        except (StatsBombFileNotFound, StatsBombOpenDataError):
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise StatsBombOpenDataError(
                f"Échec du téléchargement StatsBomb ({path}): {type(exc).__name__}"
            ) from exc
        self._cache[path] = payload
        return payload

    def fetch_competitions(self) -> list[dict[str, Any]]:
        payload = self._fetch_json("competitions.json")
        if not isinstance(payload, list):
            raise StatsBombOpenDataError("competitions.json doit être une liste.")
        return [row for row in payload if isinstance(row, dict)]

    def fetch_matches(self, competition_id: int, season_id: int) -> list[dict[str, Any]]:
        competition_id = _positive_id(competition_id, "competition_id")
        season_id = _positive_id(season_id, "season_id")
        payload = self._fetch_json(f"matches/{competition_id}/{season_id}.json")
        if not isinstance(payload, list):
            raise StatsBombOpenDataError("Le fichier de matchs doit être une liste.")
        return [row for row in payload if isinstance(row, dict)]

    def fetch_events(self, match_id: int) -> list[dict[str, Any]]:
        match_id = _positive_id(match_id, "match_id")
        payload = self._fetch_json(f"events/{match_id}.json")
        if not isinstance(payload, list):
            raise StatsBombOpenDataError("Le fichier events doit être une liste.")
        return [row for row in payload if isinstance(row, dict)]

    def fetch_lineups(self, match_id: int) -> list[dict[str, Any]]:
        match_id = _positive_id(match_id, "match_id")
        payload = self._fetch_json(f"lineups/{match_id}.json")
        if not isinstance(payload, list):
            raise StatsBombOpenDataError("Le fichier lineups doit être une liste.")
        return [row for row in payload if isinstance(row, dict)]

    def fetch_three_sixty(self, match_id: int) -> list[dict[str, Any]] | None:
        match_id = _positive_id(match_id, "match_id")
        payload = self._fetch_json(f"three-sixty/{match_id}.json", optional=True)
        if payload is None:
            return None
        if not isinstance(payload, list):
            raise StatsBombOpenDataError("Le fichier 360 doit être une liste.")
        return [row for row in payload if isinstance(row, dict)]


def collect_competition_season(
    client: StatsBombOpenDataClient,
    store: StagingStore,
    *,
    competition_id: int,
    season_id: int,
    include_three_sixty: bool = False,
) -> StatsBombCollectionReport:
    """Télécharge les matchs/events/lineups d'un couple compétition-saison."""
    competition_id = _positive_id(competition_id, "competition_id")
    season_id = _positive_id(season_id, "season_id")
    run_id = store.start_run(
        source=SOURCE,
        source_url=SOURCE_URL,
        license_id=LICENSE_ID,
        attribution=ATTRIBUTION,
        metadata={
            "competition_id": competition_id,
            "season_id": season_id,
            "include_three_sixty": include_three_sixty,
            "use_scope": "research/football analytics; no redistribution by this collector",
        },
    )
    inserted = duplicated = events_downloaded = lineups_downloaded = three_sixty_downloaded = 0

    try:
        catalogue = client.fetch_competitions()
        match_rows = client.fetch_matches(competition_id, season_id)
        metadata = next(
            (
                row for row in catalogue
                if int(row.get("competition_id") or -1) == competition_id
                and int(row.get("season_id") or -1) == season_id
            ),
            None,
        )
        if metadata is None:
            raise StatsBombOpenDataError(
                "Le couple competition_id/season_id n'est pas présent dans le catalogue."
            )

        base_observations = [
            Observation(
                dataset="competitions",
                external_id=f"{competition_id}:{season_id}",
                source_url=f"{BASE_URL}/competitions.json",
                payload=metadata,
            )
        ]
        for index, row in enumerate(match_rows):
            raw_id = row.get("match_id")
            if raw_id is None:
                raise StatsBombOpenDataError(
                    f"Match sans match_id dans {competition_id}/{season_id} (ligne {index})."
                )
            base_observations.append(
                Observation(
                    dataset="matches",
                    external_id=str(raw_id),
                    source_url=f"{BASE_URL}/matches/{competition_id}/{season_id}.json",
                    payload=row,
                )
            )
        counts = store.save_observations(
            run_id, source=SOURCE, license_id=LICENSE_ID,
            attribution=ATTRIBUTION, observations=base_observations,
        )
        inserted += counts.inserted
        duplicated += counts.duplicates

        for row in match_rows:
            match_id = _positive_id(row["match_id"], "match_id")
            events = client.fetch_events(match_id)
            lineups = client.fetch_lineups(match_id)
            observations = [
                Observation(
                    dataset="events",
                    external_id=str(match_id),
                    source_url=f"{BASE_URL}/events/{match_id}.json",
                    payload=events,
                ),
                Observation(
                    dataset="lineups",
                    external_id=str(match_id),
                    source_url=f"{BASE_URL}/lineups/{match_id}.json",
                    payload=lineups,
                ),
            ]
            events_downloaded += 1
            lineups_downloaded += 1

            if include_three_sixty:
                three_sixty = client.fetch_three_sixty(match_id)
                if three_sixty is not None:
                    observations.append(
                        Observation(
                            dataset="three_sixty",
                            external_id=str(match_id),
                            source_url=f"{BASE_URL}/three-sixty/{match_id}.json",
                            payload=three_sixty,
                        )
                    )
                    three_sixty_downloaded += 1

            counts = store.save_observations(
                run_id, source=SOURCE, license_id=LICENSE_ID,
                attribution=ATTRIBUTION, observations=observations,
            )
            inserted += counts.inserted
            duplicated += counts.duplicates

        store.finish_run(run_id, status="completed")
    except Exception as exc:
        store.finish_run(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        raise

    return StatsBombCollectionReport(
        run_id=run_id,
        competition_id=competition_id,
        season_id=season_id,
        matches_seen=len(match_rows),
        events_downloaded=events_downloaded,
        lineups_downloaded=lineups_downloaded,
        three_sixty_downloaded=three_sixty_downloaded,
        observations_inserted=inserted,
        observations_duplicated=duplicated,
        staging_path=str(store.path),
    )
