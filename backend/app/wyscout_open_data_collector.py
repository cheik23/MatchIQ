"""Collecteur Wyscout Open Event Dataset (CC BY 4.0) vers staging MatchIQ.

Le corpus historique contient des événements spatio-temporels pour cinq des
sept championnats ciblés (2017/18). Il ne fournit pas les matchs Eredivisie ni
Primeira Liga, et n'est pas un flux actuel de tracking des joueurs.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any
from urllib.parse import urljoin

import httpx

from backend.app.collection_engine import Observation, StagingStore


BASE_URL = "https://raw.githubusercontent.com/koenvo/wyscout-soccer-match-event-dataset/main"
INDEX_URL = f"{BASE_URL}/processed-v2/README.md"
SOURCE = "wyscout_open_data"
SOURCE_URL = "https://github.com/koenvo/wyscout-soccer-match-event-dataset"
LICENSE_ID = "CC-BY-4.0"
ATTRIBUTION = (
    "Pappalardo, Luca; Massucco, Emanuele (2019): Soccer match event dataset. "
    "Figshare collection DOI:10.6084/m9.figshare.c.4415000. "
    "Processed data: https://github.com/koenvo/wyscout-soccer-match-event-dataset"
)
PLAYERS_URL = "https://ndownloader.figshare.com/files/15073721"
TEAMS_URL = "https://ndownloader.figshare.com/files/15073697"
DEFAULT_MIN_INTERVAL_SECONDS = 0.5

# The published event index has no Eredivisie or Primeira Liga competition file.
LEAGUE_FILE_ALIASES: dict[str, tuple[str, ...]] = {
    "ENG1": ("english_premier", "premier_league"),
    "ESP1": ("spanish_la_liga", "la_liga"),
    "GER1": ("german_bundesliga", "bundesliga"),
    "ITA1": ("italian_serie_a", "serie_a"),
    "FRA1": ("french_ligue_1", "ligue_1"),
    "NED1": (),
    "POR1": (),
}


class WyscoutOpenDataError(RuntimeError):
    """Transport, index or payload validation error."""


class WyscoutFileNotFound(WyscoutOpenDataError):
    """An indexed event JSON file was not found."""


@dataclass(frozen=True)
class WyscoutMatch:
    match_id: int
    label: str
    match_date: str
    source_file: str
    path: str


@dataclass(frozen=True)
class WyscoutCollectionReport:
    run_id: str
    matches_available: int
    matches_selected: int
    events_downloaded: int
    event_rows: int
    metadata_downloaded: tuple[str, ...]
    observations_inserted: int
    observations_duplicated: int
    skipped_existing: int
    staging_path: str


def parse_match_index(markdown: str) -> list[WyscoutMatch]:
    """Parse la table d'index versionnée ; ignore les lignes d'en-tête."""
    if not isinstance(markdown, str) or not markdown.strip():
        raise WyscoutOpenDataError("Index Wyscout vide ou non textuel.")
    pattern = re.compile(
        r"^\|\s*\[(\d+)\]\(([^)]+)\)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|$"
    )
    matches: list[WyscoutMatch] = []
    seen: set[int] = set()
    for line in markdown.splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        match_id = int(match.group(1))
        relative_path = match.group(2).strip()
        label = match.group(3).strip()
        match_date = match.group(4).strip()
        source_file = match.group(5).strip()
        if match_id <= 0 or match_id in seen:
            raise WyscoutOpenDataError(f"Identifiant de match dupliqué/invalide: {match_id}")
        if relative_path.startswith("/") or ".." in relative_path.split("/"):
            raise WyscoutOpenDataError(f"Chemin de match invalide dans l'index: {relative_path}")
        if not relative_path.endswith(".json") or not source_file.endswith(".json"):
            raise WyscoutOpenDataError(f"Entrée d'index invalide pour le match {match_id}.")
        seen.add(match_id)
        matches.append(
            WyscoutMatch(
                match_id=match_id,
                label=label,
                match_date=match_date,
                source_file=source_file,
                path=relative_path,
            )
        )
    if not matches:
        raise WyscoutOpenDataError("Aucun match lisible dans l'index Wyscout.")
    return matches


def league_for_match(match: WyscoutMatch) -> str | None:
    source = match.source_file.casefold()
    for code, aliases in LEAGUE_FILE_ALIASES.items():
        if aliases and any(alias in source for alias in aliases):
            return code
    return None


class WyscoutOpenDataClient:
    """Client HTTP public, cadence conservatrice, aucune relance automatique."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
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
            timeout=timeout_seconds,
            follow_redirects=True,
            transport=transport,
            headers={
                "User-Agent": "MatchIQ/4.0 (football analytics research)",
                "Accept": "application/json, text/plain",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "WyscoutOpenDataClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get(self, url: str, *, missing_ok: bool = False) -> httpx.Response | None:
        now = self._clock()
        if self._last_request_at is not None:
            wait = self.min_interval_seconds - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
        self._last_request_at = self._clock()
        try:
            response = self._client.get(url)
            if response.status_code == 404:
                if missing_ok:
                    return None
                raise WyscoutFileNotFound(f"Fichier absent: {url}")
            if response.status_code == 429:
                raise WyscoutOpenDataError(
                    "Source Wyscout/GitHub a renvoyé HTTP 429; arrêt sans retry."
                )
            response.raise_for_status()
            return response
        except (WyscoutFileNotFound, WyscoutOpenDataError):
            raise
        except httpx.HTTPError as exc:
            raise WyscoutOpenDataError(
                f"Échec HTTP sur la source Wyscout: {type(exc).__name__}"
            ) from exc

    def fetch_index(self) -> list[WyscoutMatch]:
        response = self._get(INDEX_URL)
        assert response is not None
        try:
            markdown = response.content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise WyscoutOpenDataError("Index Wyscout non UTF-8.") from exc
        return parse_match_index(markdown)

    def fetch_events(self, match: WyscoutMatch) -> list[dict[str, Any]]:
        if match.match_id <= 0 or "/" in match.path or ".." in match.path.split("/"):
            raise ValueError("Entrée de match invalide.")
        url = urljoin(BASE_URL + "/", "processed-v2/" + match.path.removeprefix("files/"))
        # L'index contient files/<id>.json ; URL finale contrôlée explicitement.
        url = f"{BASE_URL}/processed-v2/files/{match.match_id}.json"
        response = self._get(url)
        assert response is not None
        try:
            payload = response.json()
        except ValueError as exc:
            raise WyscoutOpenDataError(f"JSON invalide pour le match {match.match_id}.") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise WyscoutOpenDataError(
                f"Structure attendue {{'events': [...]}} absente pour {match.match_id}."
            )
        events = payload["events"]
        if any(not isinstance(event, dict) for event in events):
            raise WyscoutOpenDataError(f"Événement non objet dans le match {match.match_id}.")
        return events

    def fetch_metadata(self, kind: str) -> Any:
        urls = {"players": PLAYERS_URL, "teams": TEAMS_URL}
        if kind not in urls:
            raise ValueError("Métadonnée Wyscout non autorisée.")
        response = self._get(urls[kind])
        assert response is not None
        try:
            payload = response.json()
        except ValueError as exc:
            raise WyscoutOpenDataError(f"JSON {kind} invalide.") from exc
        if not isinstance(payload, (list, dict)):
            raise WyscoutOpenDataError(f"Structure {kind} inattendue.")
        return payload


def collect_wyscout_open_data(
    client: WyscoutOpenDataClient,
    store: StagingStore,
    *,
    league_codes: tuple[str, ...] | None = None,
    match_id: int | None = None,
    limit: int | None = None,
    include_metadata: bool = True,
    refresh: bool = False,
) -> WyscoutCollectionReport:
    if match_id is not None and match_id <= 0:
        raise ValueError("match_id doit être positif.")
    if limit is not None and not 1 <= limit <= 1941:
        raise ValueError("limit doit être compris entre 1 et 1941.")
    allowed_codes = set(LEAGUE_FILE_ALIASES)
    selected_codes = set(league_codes or ("ENG1", "ESP1", "GER1", "ITA1", "FRA1", "NED1", "POR1"))
    unknown = selected_codes - allowed_codes
    if unknown:
        raise ValueError(f"Codes de ligue inconnus: {sorted(unknown)}")

    run_id = store.start_run(
        source=SOURCE,
        source_url=SOURCE_URL,
        license_id=LICENSE_ID,
        attribution=ATTRIBUTION,
        metadata={
            "league_codes": sorted(selected_codes),
            "match_id": match_id,
            "limit": limit,
            "include_metadata": include_metadata,
            "refresh": refresh,
            "published_scope": "2017/18 events; five of seven domestic leagues plus tournaments",
        },
    )
    inserted = duplicated = event_rows = events_downloaded = skipped = 0
    metadata_downloaded: list[str] = []
    try:
        index = client.fetch_index()
        index_observation = Observation(
            dataset="match_index",
            external_id="processed-v2-index",
            source_url=INDEX_URL,
            payload=[
                {
                    "match_id": entry.match_id,
                    "label": entry.label,
                    "date": entry.match_date,
                    "source_file": entry.source_file,
                    "path": entry.path,
                    "league_code": league_for_match(entry),
                }
                for entry in index
            ],
        )
        counts = store.save_observations(
            run_id, source=SOURCE, license_id=LICENSE_ID,
            attribution=ATTRIBUTION, observations=[index_observation],
        )
        inserted += counts.inserted
        duplicated += counts.duplicates

        selected = [
            entry for entry in index
            if league_for_match(entry) in selected_codes
        ]
        if match_id is not None:
            selected = [entry for entry in index if entry.match_id == match_id]
            if not selected:
                raise WyscoutOpenDataError(f"Match {match_id} absent de l'index.")
        if limit is not None:
            selected = selected[:limit]

        for entry in selected:
            if (
                not refresh
                and store.has_observation(
                    source=SOURCE, dataset="events", external_id=str(entry.match_id)
                )
            ):
                skipped += 1
                continue
            events = client.fetch_events(entry)
            counts = store.save_observations(
                run_id,
                source=SOURCE,
                license_id=LICENSE_ID,
                attribution=ATTRIBUTION,
                observations=[
                    Observation(
                        dataset="events",
                        external_id=str(entry.match_id),
                        source_url=f"{BASE_URL}/processed-v2/files/{entry.match_id}.json",
                        payload={
                            "match_id": entry.match_id,
                            "index_label": entry.label,
                            "index_date": entry.match_date,
                            "source_file": entry.source_file,
                            "league_code": league_for_match(entry),
                            "events": events,
                        },
                    )
                ],
            )
            inserted += counts.inserted
            duplicated += counts.duplicates
            events_downloaded += 1
            event_rows += len(events)

        if include_metadata:
            for kind in ("players", "teams"):
                if (
                    not refresh
                    and store.has_observation(
                        source=SOURCE, dataset=kind, external_id=f"all_{kind}"
                    )
                ):
                    skipped += 1
                    continue
                metadata = client.fetch_metadata(kind)
                url = PLAYERS_URL if kind == "players" else TEAMS_URL
                counts = store.save_observations(
                    run_id,
                    source=SOURCE,
                    license_id=LICENSE_ID,
                    attribution=ATTRIBUTION,
                    observations=[
                        Observation(
                            dataset=kind,
                            external_id=f"all_{kind}",
                            source_url=url,
                            payload=metadata,
                        )
                    ],
                )
                inserted += counts.inserted
                duplicated += counts.duplicates
                metadata_downloaded.append(kind)

        store.finish_run(run_id, status="completed")
    except Exception as exc:
        store.finish_run(
            run_id, status="failed", error=f"{type(exc).__name__}: {exc}"
        )
        raise

    return WyscoutCollectionReport(
        run_id=run_id,
        matches_available=len(index),
        matches_selected=len(selected),
        events_downloaded=events_downloaded,
        event_rows=event_rows,
        metadata_downloaded=tuple(metadata_downloaded),
        observations_inserted=inserted,
        observations_duplicated=duplicated,
        skipped_existing=skipped,
        staging_path=str(store.path),
    )
