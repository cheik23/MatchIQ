"""Collecteur des CSV Open-Matchday pour les sept premières divisions européennes.

Cette compilation est réservée à l'usage informatif/non commercial décrit par
le dépôt source. Les droits des fournisseurs amont restent applicables.
Le CLI exige un accusé de prise en compte des conditions avant tout appel.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
import io
import re
import time
from typing import Any

import httpx

from backend.app.collection_engine import Observation, StagingStore


BASE_URL = "https://raw.githubusercontent.com/oladeeayo/open-matchday/master/data"
SOURCE = "open_matchday"
SOURCE_URL = "https://github.com/oladeeayo/open-matchday"
LICENSE_ID = "OPEN-MATCHDAY-NONCOMMERCIAL-COMPILATION-TERMS"
ATTRIBUTION = (
    "Source: open-matchday (https://github.com/oladeeayo/open-matchday). "
    "Compilation for informational, non-commercial use only; upstream provider "
    "rights and attribution requirements remain applicable."
)
DEFAULT_MIN_INTERVAL_SECONDS = 0.5


@dataclass(frozen=True)
class LeagueSpec:
    code: str
    name: str
    country: str
    folder: str


TOP_SEVEN_LEAGUES: tuple[LeagueSpec, ...] = (
    LeagueSpec("ENG1", "Premier League", "England", "ENG_1_premier-league"),
    LeagueSpec("ESP1", "La Liga", "Spain", "ESP_1_la-liga"),
    LeagueSpec("GER1", "Bundesliga", "Germany", "GER_1_bundesliga"),
    LeagueSpec("ITA1", "Serie A", "Italy", "ITA_1_serie-a"),
    LeagueSpec("FRA1", "Ligue 1", "France", "FRA_1_ligue-1"),
    LeagueSpec("NED1", "Eredivisie", "Netherlands", "NED_1_eredivisie"),
    LeagueSpec("POR1", "Primeira Liga", "Portugal", "POR_1_primeira-liga"),
)
LEAGUES_BY_CODE = {league.code: league for league in TOP_SEVEN_LEAGUES}
DATASET_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "results": frozenset({"date", "home", "away"}),
    "fixtures": frozenset({"date", "home", "away"}),
    "goals": frozenset({"date", "home", "away", "minute"}),
}
DATASETS = tuple(DATASET_REQUIRED_COLUMNS)


class OpenMatchdayError(RuntimeError):
    """Transport, status or CSV schema error from open-matchday."""


class OpenMatchdayFileNotFound(OpenMatchdayError):
    """Requested CSV is not published for a league/season."""


@dataclass(frozen=True)
class OpenMatchdayCollectionReport:
    run_id: str
    league_code: str
    league_name: str
    season_code: str
    rows_by_dataset: dict[str, int]
    matches_by_dataset: dict[str, int]
    observations_inserted: int
    observations_duplicated: int
    staging_path: str


def validate_season_code(value: str) -> str:
    season = str(value or "").strip()
    if not re.fullmatch(r"\d{4}", season):
        raise ValueError("Le code saison doit contenir quatre chiffres, par ex. 2627.")
    start_year = int(season[:2])
    end_year = int(season[2:])
    if end_year != (start_year + 1) % 100:
        raise ValueError("Code saison invalide : les deux années doivent être consécutives.")
    return season


def resolve_league(value: str) -> LeagueSpec:
    league = LEAGUES_BY_CODE.get(str(value or "").strip().upper())
    if league is None:
        raise ValueError(
            "Ligue inconnue. Codes acceptés : " + ", ".join(LEAGUES_BY_CODE)
        )
    return league


def _clean_row(row: dict[str | None, Any]) -> dict[str, str | None]:
    cleaned: dict[str, str | None] = {}
    for key, value in row.items():
        if key is None:
            # Preserve malformed surplus CSV columns rather than discarding them.
            extras = [str(item) for item in (value or [])]
            cleaned["_extra_fields"] = "|".join(extras) if extras else None
            continue
        text = str(value).strip() if value is not None else ""
        cleaned[str(key).strip()] = text if text else None
    return cleaned


def _stable_match_id(league: LeagueSpec, season: str, row: dict[str, Any]) -> str:
    match_date = str(row.get("date") or "").strip()
    home = str(row.get("home") or "").strip()
    away = str(row.get("away") or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", match_date):
        raise OpenMatchdayError(f"Date de match absente ou invalide : {match_date!r}")
    if not home or not away:
        raise OpenMatchdayError("Une ligne match doit contenir home et away.")
    # Stable source-local identity is based on ordered home/away team names,
    # not the scheduled date. A postponed fixture therefore retains its ID
    # when the upstream source changes its date. No cross-provider fuzzy merge.
    pair = f"{home.casefold()}\0{away.casefold()}".encode("utf-8")
    digest = hashlib.sha256(pair).hexdigest()[:20]
    return f"{league.code}:{season}:{digest}"


class OpenMatchdayClient:
    """Client CSV avec cadence, contrôle du schéma et aucune relance automatique."""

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
        if min_interval_seconds < 0.2:
            raise ValueError("La cadence minimale doit être >= 0,2 seconde.")
        self.min_interval_seconds = min_interval_seconds
        self.timeout_seconds = timeout_seconds
        self._clock = clock
        self._sleep = sleep
        self._last_request_at: float | None = None
        self._client = httpx.Client(
            base_url=BASE_URL + "/",
            timeout=timeout_seconds,
            follow_redirects=False,
            transport=transport,
            headers={
                "User-Agent": "MatchIQ/4.0 (football analytics research)",
                "Accept": "text/csv",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "OpenMatchdayClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def fetch_csv(
        self,
        league: LeagueSpec,
        season_code: str,
        dataset: str,
        *,
        optional: bool = False,
    ) -> tuple[list[dict[str, str | None]] | None, str, str | None]:
        season = validate_season_code(season_code)
        if dataset not in DATASET_REQUIRED_COLUMNS:
            raise ValueError(f"Dataset non autorisé : {dataset}")
        if league.code not in LEAGUES_BY_CODE:
            raise ValueError("La ligue ne fait pas partie du périmètre Top 7.")
        path = f"{league.folder}/{dataset}_{season}.csv"
        source_url = f"{BASE_URL}/{path}"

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
                    return None, source_url, None
                raise OpenMatchdayFileNotFound(f"CSV absent : {source_url}")
            if response.status_code == 429:
                raise OpenMatchdayError(
                    "GitHub Raw a renvoyé HTTP 429. Collecte interrompue sans retry."
                )
            response.raise_for_status()
        except (OpenMatchdayFileNotFound, OpenMatchdayError):
            raise
        except httpx.HTTPError as exc:
            raise OpenMatchdayError(
                f"Échec du téléchargement {path}: {type(exc).__name__}"
            ) from exc

        text = response.content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        columns = set(reader.fieldnames or [])
        missing = DATASET_REQUIRED_COLUMNS[dataset] - columns
        if not reader.fieldnames or missing:
            raise OpenMatchdayError(
                f"En-tête CSV invalide pour {path}; colonnes manquantes: {sorted(missing)}"
            )
        rows = [_clean_row(row) for row in reader]
        for index, row in enumerate(rows, start=2):
            try:
                _stable_match_id(league, season, row)
            except OpenMatchdayError as exc:
                raise OpenMatchdayError(f"{path}, ligne {index}: {exc}") from exc
        return rows, source_url, hashlib.sha256(response.content).hexdigest()


def collect_league_season(
    client: OpenMatchdayClient,
    store: StagingStore,
    *,
    league_code: str,
    season_code: str = "2627",
) -> OpenMatchdayCollectionReport:
    league = resolve_league(league_code)
    season = validate_season_code(season_code)
    run_id = store.start_run(
        source=SOURCE,
        source_url=SOURCE_URL,
        license_id=LICENSE_ID,
        attribution=ATTRIBUTION,
        metadata={
            "league_code": league.code,
            "league_name": league.name,
            "country": league.country,
            "folder": league.folder,
            "season_code": season,
            "usage_restriction": "informational_noncommercial_only",
            "upstream_provider_terms_remain_applicable": True,
        },
    )
    inserted = duplicated = 0
    rows_by_dataset: dict[str, int] = {}
    matches_by_dataset: dict[str, int] = {}
    try:
        for dataset in DATASETS:
            rows, source_url, file_sha256 = client.fetch_csv(
                league, season, dataset, optional=(dataset == "goals")
            )
            if rows is None:
                rows = []
            grouped: dict[str, list[dict[str, str | None]]] = {}
            for row in rows:
                match_id = _stable_match_id(league, season, row)
                grouped.setdefault(match_id, []).append(row)

            observations = [
                Observation(
                    dataset=dataset,
                    external_id=match_id,
                    source_url=source_url,
                    payload={
                        "league_code": league.code,
                        "league_name": league.name,
                        "season_code": season,
                        "dataset": dataset,
                        "rows": match_rows,
                    },
                )
                for match_id, match_rows in sorted(grouped.items())
            ]
            observations.append(
                Observation(
                    dataset="file_manifests",
                    external_id=f"{league.code}:{season}:{dataset}",
                    source_url=source_url,
                    payload={
                        "published": file_sha256 is not None,
                        "file_sha256": file_sha256,
                        "row_count": len(rows),
                        "match_count": len(grouped),
                        # This list describes the current upstream snapshot.
                        # Consumers can ignore old rows no longer present in
                        # a later file manifest (e.g. stale postponed fixtures).
                        "external_ids": sorted(grouped),
                        "columns": sorted(rows[0]) if rows else [],
                        "season_code": season,
                    },
                )
            )
            counts = store.save_observations(
                run_id,
                source=SOURCE,
                license_id=LICENSE_ID,
                attribution=ATTRIBUTION,
                observations=observations,
            )
            inserted += counts.inserted
            duplicated += counts.duplicates
            rows_by_dataset[dataset] = len(rows)
            matches_by_dataset[dataset] = len(grouped)

        store.finish_run(run_id, status="completed")
    except Exception as exc:
        store.finish_run(
            run_id, status="failed", error=f"{type(exc).__name__}: {exc}"
        )
        raise

    return OpenMatchdayCollectionReport(
        run_id=run_id,
        league_code=league.code,
        league_name=league.name,
        season_code=season,
        rows_by_dataset=rows_by_dataset,
        matches_by_dataset=matches_by_dataset,
        observations_inserted=inserted,
        observations_duplicated=duplicated,
        staging_path=str(store.path),
    )


def collect_top_seven(
    client: OpenMatchdayClient,
    store: StagingStore,
    *,
    season_code: str = "2627",
    league_codes: tuple[str, ...] | None = None,
) -> list[OpenMatchdayCollectionReport]:
    selected = league_codes or tuple(league.code for league in TOP_SEVEN_LEAGUES)
    if len(set(selected)) != len(selected):
        raise ValueError("Une même ligue a été demandée plusieurs fois.")
    return [
        collect_league_season(
            client, store, league_code=code, season_code=season_code
        )
        for code in selected
    ]
