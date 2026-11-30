"""Collecteur incrémental OpenLigaDB, source football sous ODbL 1.0.

L'API est publique, sans clé ni quota contractuel, mais documente une limite
technique de 60 requêtes/minute et demande des appels économes. Le client
utilise une cadence par défaut de 2,1 s (moins de 29 requêtes/minute), aucun
retry automatique et des checkpoints par journée.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from backend.app.collection_engine import Observation, StagingStore


BASE_URL = "https://api.openligadb.de"
SOURCE = "openligadb"
SOURCE_URL = "https://www.openligadb.de/"
LICENSE_ID = "ODbL-1.0"
ATTRIBUTION = "Source: OpenLigaDB (https://www.openligadb.de), data licensed under ODbL 1.0."
DEFAULT_MIN_INTERVAL_SECONDS = 2.1


class OpenLigaDBError(RuntimeError):
    """Transport, status or data-shape error returned by OpenLigaDB."""


class OpenLigaDBNotFound(OpenLigaDBError):
    """The requested optional resource is not published for this league/season."""


@dataclass(frozen=True)
class CollectionReport:
    run_id: str
    league_shortcut: str
    season: int
    groups_seen: int
    groups_changed: int
    match_count: int
    match_details_count: int
    observations_inserted: int
    observations_duplicated: int
    staging_path: str


def validate_league_shortcut(value: str) -> str:
    shortcut = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,19}", shortcut):
        raise ValueError("league_shortcut invalide.")
    return shortcut


def validate_season(value: int) -> int:
    season = int(value)
    if not 1900 <= season <= 2100:
        raise ValueError("Saison hors limites.")
    return season


def _as_rows(payload: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise OpenLigaDBError(f"Réponse {label} inattendue : liste attendue.")
    return [row for row in payload if isinstance(row, dict)]


class OpenLigaDBClient:
    """Client HTTP sobre : délai minimal, cache en mémoire et zéro retry."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 15.0,
        min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
        transport: httpx.BaseTransport | None = None,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds doit être positif.")
        if min_interval_seconds < 2.0:
            raise ValueError(
                "La cadence doit être d'au moins 2 secondes pour rester sous "
                "la limite documentée de 60 requêtes/minute."
            )
        self.timeout_seconds = timeout_seconds
        self.min_interval_seconds = min_interval_seconds
        self._clock = clock
        self._sleep = sleep
        self._last_request_at: float | None = None
        self._cache: dict[str, Any] = {}
        self._client = httpx.Client(
            base_url=BASE_URL,
            timeout=timeout_seconds,
            follow_redirects=False,
            transport=transport,
            headers={
                "User-Agent": "MatchIQ/4.0 (local football data research)",
                "Accept": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "OpenLigaDBClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get_json(self, path: str, *, cache: bool = True) -> tuple[Any, str]:
        normalized_path = "/" + path.lstrip("/")
        if cache and normalized_path in self._cache:
            return self._cache[normalized_path], f"{BASE_URL}{normalized_path}"

        now = self._clock()
        if self._last_request_at is not None:
            wait = self.min_interval_seconds - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)

        # Marque l'heure avant l'appel pour appliquer aussi la cadence après
        # une erreur réseau (aucune relance automatique ne suit).
        self._last_request_at = self._clock()
        url = f"{BASE_URL}{normalized_path}"
        try:
            response = self._client.get(normalized_path)
            if response.status_code == 429:
                raise OpenLigaDBError(
                    "OpenLigaDB a renvoyé HTTP 429. Collecte interrompue sans retry."
                )
            if response.status_code == 404:
                raise OpenLigaDBNotFound(f"Ressource OpenLigaDB absente : {normalized_path}")
            response.raise_for_status()
            payload = response.json()
        except OpenLigaDBError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise OpenLigaDBError(
                f"Échec OpenLigaDB sur {normalized_path}: {type(exc).__name__}"
            ) from exc

        if cache:
            self._cache[normalized_path] = payload
        return payload, url

    def fetch_available_leagues(self, season: int | None = None) -> list[dict[str, Any]]:
        if season is None:
            path = "/getavailableleagues"
        else:
            path = f"/getavailableleagues/{validate_season(season)}"
        payload, _ = self._get_json(path)
        rows = _as_rows(payload, "available leagues")
        # Ne conserve que les sports explicitement identifiés comme football.
        # Si l'API omet le sport, on n'affirme pas que l'entrée est du football.
        football: list[dict[str, Any]] = []
        for row in rows:
            sport = row.get("sport")
            sport_name = (
                sport.get("sportName") or sport.get("name") or ""
                if isinstance(sport, dict)
                else sport if isinstance(sport, str)
                else row.get("sportName", "")
            )
            if str(sport_name).strip().casefold() in {"football", "soccer", "fußball", "fussball"}:
                football.append(row)
        return football

    def fetch_groups(self, shortcut: str, season: int) -> list[dict[str, Any]]:
        shortcut, season = validate_league_shortcut(shortcut), validate_season(season)
        payload, _ = self._get_json(f"/getavailablegroups/{quote(shortcut)}/{season}")
        return _as_rows(payload, "groups")

    def fetch_teams(self, shortcut: str, season: int) -> list[dict[str, Any]]:
        shortcut, season = validate_league_shortcut(shortcut), validate_season(season)
        payload, _ = self._get_json(f"/getavailableteams/{quote(shortcut)}/{season}")
        return _as_rows(payload, "teams")

    def fetch_table(self, shortcut: str, season: int) -> list[dict[str, Any]]:
        shortcut, season = validate_league_shortcut(shortcut), validate_season(season)
        payload, _ = self._get_json(f"/getbltable/{quote(shortcut)}/{season}")
        return _as_rows(payload, "league table")

    def fetch_group_table(self, shortcut: str, season: int) -> list[dict[str, Any]]:
        shortcut, season = validate_league_shortcut(shortcut), validate_season(season)
        payload, _ = self._get_json(f"/getgrouptable/{quote(shortcut)}/{season}")
        return _as_rows(payload, "group table")

    def fetch_goal_getters(self, shortcut: str, season: int) -> list[dict[str, Any]]:
        shortcut, season = validate_league_shortcut(shortcut), validate_season(season)
        payload, _ = self._get_json(f"/getgoalgetters/{quote(shortcut)}/{season}")
        return _as_rows(payload, "goal getters")

    def fetch_result_types(self) -> list[dict[str, Any]]:
        payload, _ = self._get_json("/getresulttypes")
        return _as_rows(payload, "result types")

    def fetch_matchday_changed_at(
        self, shortcut: str, season: int, group_id: int
    ) -> str:
        shortcut, season = validate_league_shortcut(shortcut), validate_season(season)
        group_id = int(group_id)
        if not 0 <= group_id <= 500:
            raise ValueError("group_id hors limites.")
        payload, _ = self._get_json(
            f"/getlastchangedate/{quote(shortcut)}/{season}/{group_id}",
            cache=False,
        )
        if isinstance(payload, str):
            return payload
        if isinstance(payload, dict):
            for key in ("lastChangeDate", "lastChanged", "dateTime", "value"):
                if payload.get(key) is not None:
                    return str(payload[key])
        raise OpenLigaDBError(
            f"Date de dernière modification illisible pour {shortcut}/{season}/{group_id}."
        )

    def fetch_matchday_matches(
        self, shortcut: str, season: int, group_id: int
    ) -> list[dict[str, Any]]:
        shortcut, season = validate_league_shortcut(shortcut), validate_season(season)
        group_id = int(group_id)
        if not 0 <= group_id <= 500:
            raise ValueError("group_id hors limites.")
        payload, _ = self._get_json(
            f"/getmatchdata/{quote(shortcut)}/{season}/{group_id}",
            cache=False,
        )
        return _as_rows(payload, "matchday matches")

    def fetch_season_matches(self, shortcut: str, season: int) -> list[dict[str, Any]]:
        shortcut, season = validate_league_shortcut(shortcut), validate_season(season)
        payload, _ = self._get_json(
            f"/getmatchdata/{quote(shortcut)}/{season}", cache=False
        )
        return _as_rows(payload, "season matches")

    def fetch_match(self, match_id: int) -> dict[str, Any]:
        match_id = int(match_id)
        if match_id <= 0:
            raise ValueError("match_id doit être positif.")
        payload, _ = self._get_json(f"/getmatchdata/{match_id}", cache=False)
        if not isinstance(payload, dict):
            raise OpenLigaDBError("Réponse match detail inattendue.")
        return payload


def _first_value(row: dict[str, Any], keys: tuple[str, ...], fallback: str) -> str:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value)
    return fallback


def _observation(
    dataset: str,
    external_id: str,
    payload: Any,
    *,
    source_url: str,
) -> Observation:
    return Observation(
        dataset=dataset,
        external_id=external_id,
        source_url=source_url,
        payload=payload,
    )


def collect_league_season(
    client: OpenLigaDBClient,
    store: StagingStore,
    *,
    league_shortcut: str,
    season: int,
    include_match_details: bool = False,
    full_refresh: bool = False,
) -> CollectionReport:
    """Collecte catalogue, journées, matchs, classement, équipes et buteurs.

    Les réponses brutes sont stockées dans le staging indépendant. Les scores,
    noms ou identités ne sont jamais copiés dans les tables canoniques.
    """
    shortcut, season = validate_league_shortcut(league_shortcut), validate_season(season)
    run_id = store.start_run(
        source=SOURCE,
        source_url=SOURCE_URL,
        license_id=LICENSE_ID,
        attribution=ATTRIBUTION,
        metadata={
            "league_shortcut": shortcut,
            "season": season,
            "include_match_details": include_match_details,
            "full_refresh": full_refresh,
        },
    )
    inserted = duplicated = 0
    groups_seen = groups_changed = match_count = details_count = 0
    try:
        # Capture de la réponse brute des points de données globaux.
        datasets: list[tuple[str, str, list[dict[str, Any]], str]] = []

        groups = client.fetch_groups(shortcut, season)
        groups_seen = len(groups)
        group_url = f"{BASE_URL}/getavailablegroups/{shortcut}/{season}"
        datasets.append(("groups", f"{shortcut}:{season}", groups, group_url))

        teams = client.fetch_teams(shortcut, season)
        datasets.append((
            "teams", f"{shortcut}:{season}", teams,
            f"{BASE_URL}/getavailableteams/{shortcut}/{season}",
        ))

        table = client.fetch_table(shortcut, season)
        datasets.append((
            "league_table", f"{shortcut}:{season}", table,
            f"{BASE_URL}/getbltable/{shortcut}/{season}",
        ))

        # Certains championnats n'ont pas de tableau de groupe. Seul un 404
        # explicite est traité comme absence ; 429 et autres erreurs arrêtent
        # toujours la collecte.
        try:
            group_table = client.fetch_group_table(shortcut, season)
        except OpenLigaDBNotFound:
            group_table = []
        datasets.append((
            "group_table", f"{shortcut}:{season}", group_table,
            f"{BASE_URL}/getgrouptable/{shortcut}/{season}",
        ))

        goal_getters = client.fetch_goal_getters(shortcut, season)
        datasets.append((
            "goal_getters", f"{shortcut}:{season}", goal_getters,
            f"{BASE_URL}/getgoalgetters/{shortcut}/{season}",
        ))

        result_types = client.fetch_result_types()
        datasets.append((
            "result_types", "global", result_types,
            f"{BASE_URL}/getresulttypes",
        ))

        for dataset, external_id, rows, url in datasets:
            observations = [
                _observation(
                    dataset,
                    _first_value(
                        row,
                        ("groupOrderID", "teamID", "teamId", "teamName", "goalGetterID", "goalGetterId", "resultTypeID", "resultTypeId", "id"),
                        f"{external_id}:{index}",
                    ),
                    row,
                    source_url=url,
                )
                for index, row in enumerate(rows)
            ]
            counts = store.save_observations(
                run_id, source=SOURCE, license_id=LICENSE_ID,
                attribution=ATTRIBUTION, observations=observations,
            )
            inserted += counts.inserted
            duplicated += counts.duplicates
            # Empty source responses are still auditable in run metadata.
            if not rows:
                store.save_observations(
                    run_id, source=SOURCE, license_id=LICENSE_ID,
                    attribution=ATTRIBUTION,
                    observations=[
                        _observation(
                            f"{dataset}_snapshot",
                            external_id,
                            {"items": [], "empty": True},
                            source_url=url,
                        )
                    ],
                )

        match_rows: dict[str, dict[str, Any]] = {}
        if not groups:
            # Certaines coupes ou compétitions communautaires ne publient pas
            # de groupes/journées : utiliser alors le calendrier saisonnier.
            season_rows = client.fetch_season_matches(shortcut, season)
            url = f"{BASE_URL}/getmatchdata/{shortcut}/{season}"
            observations = []
            for index, row in enumerate(season_rows):
                match_id = _first_value(row, ("matchID", "matchId", "id"), f"{shortcut}:{season}:{index}")
                match_rows[match_id] = row
                observations.append(_observation(
                    "matches", match_id, row, source_url=url
                ))
            counts = store.save_observations(
                run_id, source=SOURCE, license_id=LICENSE_ID,
                attribution=ATTRIBUTION, observations=observations,
            )
            inserted += counts.inserted
            duplicated += counts.duplicates
            match_count += len(season_rows)

        for group in groups:
            group_id_raw = group.get("groupOrderID", group.get("groupId", group.get("id")))
            if group_id_raw is None:
                continue
            group_id = int(group_id_raw)
            scope_key = f"{shortcut}:{season}:{group_id}"
            changed_at = client.fetch_matchday_changed_at(shortcut, season, group_id)
            previous = store.get_checkpoint(
                source=SOURCE, dataset="matchday", scope_key=scope_key
            )
            if not full_refresh and previous == changed_at:
                continue

            groups_changed += 1
            rows = client.fetch_matchday_matches(shortcut, season, group_id)
            url = f"{BASE_URL}/getmatchdata/{shortcut}/{season}/{group_id}"
            observations = []
            for index, row in enumerate(rows):
                match_id = _first_value(row, ("matchID", "matchId", "id"), f"{scope_key}:{index}")
                match_rows[match_id] = row
                observations.append(_observation(
                    "matches", match_id, row, source_url=url
                ))

            counts = store.save_observations(
                run_id, source=SOURCE, license_id=LICENSE_ID,
                attribution=ATTRIBUTION, observations=observations,
            )
            inserted += counts.inserted
            duplicated += counts.duplicates
            match_count += len(rows)
            store.set_checkpoint(
                source=SOURCE, dataset="matchday", scope_key=scope_key,
                value=changed_at,
            )

        if include_match_details:
            for match_id in sorted(match_rows):
                if not match_id.isdigit():
                    continue
                detail = client.fetch_match(int(match_id))
                counts = store.save_observations(
                    run_id,
                    source=SOURCE,
                    license_id=LICENSE_ID,
                    attribution=ATTRIBUTION,
                    observations=[
                        _observation(
                            "match_details", match_id, detail,
                            source_url=f"{BASE_URL}/getmatchdata/{match_id}",
                        )
                    ],
                )
                inserted += counts.inserted
                duplicated += counts.duplicates
                details_count += 1

        store.finish_run(run_id, status="completed")
    except Exception as exc:
        store.finish_run(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        raise

    return CollectionReport(
        run_id=run_id,
        league_shortcut=shortcut,
        season=season,
        groups_seen=groups_seen,
        groups_changed=groups_changed,
        match_count=match_count,
        match_details_count=details_count,
        observations_inserted=inserted,
        observations_duplicated=duplicated,
        staging_path=str(store.path),
    )
