"""Collecteur CSV Football-Data.co.uk pour les sept grands championnats.

La source publie des résultats, statistiques de match et colonnes de cotes dont
les noms varient selon saisons et bookmakers. Le collecteur conserve toutes les
colonnes brutes, sans normaliser les cotes ni transformer les champs absents.
Les conditions de la source doivent être vérifiées ; le CLI impose une
reconnaissance d'usage personnel/non commercial. Pas de redistribution.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
import io
import re
import time
from datetime import datetime
from typing import Any

import httpx

from backend.app.collection_engine import Observation, StagingStore


BASE_URL = "https://www.football-data.co.uk/mmz4281"
SOURCE = "football_data_uk"
SOURCE_URL = "https://www.football-data.co.uk/"
NOTES_URL = "https://www.football-data.co.uk/notes.txt"
LICENSE_ID = "FOOTBALL-DATA-PERSONAL-NONCOMMERCIAL-TERMS-REVIEW_REQUIRED"
ATTRIBUTION = (
    "Source: Football-Data.co.uk (https://www.football-data.co.uk/). "
    "Please retain source attribution and verify upstream terms before use; "
    "this collector is restricted to personal, non-commercial research."
)
DEFAULT_MIN_INTERVAL_SECONDS = 1.0


@dataclass(frozen=True)
class FootballDataLeague:
    code: str
    label: str
    country: str


TOP_SEVEN: tuple[FootballDataLeague, ...] = (
    FootballDataLeague("E0", "Premier League", "England"),
    FootballDataLeague("SP1", "La Liga", "Spain"),
    FootballDataLeague("D1", "Bundesliga", "Germany"),
    FootballDataLeague("I1", "Serie A", "Italy"),
    FootballDataLeague("F1", "Ligue 1", "France"),
    FootballDataLeague("N1", "Eredivisie", "Netherlands"),
    FootballDataLeague("P1", "Primeira Liga", "Portugal"),
)
LEAGUES_BY_CODE = {league.code: league for league in TOP_SEVEN}
REQUIRED_COLUMNS = frozenset({"Date", "HomeTeam", "AwayTeam"})


class FootballDataError(RuntimeError):
    """Transport, status or CSV schema error from Football-Data.co.uk."""


@dataclass(frozen=True)
class FootballDataReport:
    run_id: str
    league_code: str
    league_name: str
    season_code: str
    published: bool
    rows_seen: int
    observations_inserted: int
    observations_duplicated: int
    odds_columns_present: tuple[str, ...]
    statistics_columns_present: tuple[str, ...]
    source_url: str
    staging_path: str


def validate_season_code(value: str) -> str:
    season = str(value or "").strip()
    if not re.fullmatch(r"\d{4}", season):
        raise ValueError("Le code saison doit contenir 4 chiffres, ex. 2627.")
    start_year, end_year = int(season[:2]), int(season[2:])
    if end_year != (start_year + 1) % 100:
        raise ValueError("Code saison Football-Data invalide.")
    return season


def season_codes_between(start_year: int = 1993, end_year: int = 2026) -> tuple[str, ...]:
    if not 1993 <= start_year <= end_year <= 2098:
        raise ValueError("Bornes de saisons hors plage autorisée.")
    return tuple(
        f"{year % 100:02d}{(year + 1) % 100:02d}"
        for year in range(start_year, end_year + 1)
    )


def resolve_league(code: str) -> FootballDataLeague:
    league = LEAGUES_BY_CODE.get(str(code or "").strip().upper())
    if league is None:
        raise ValueError("Ligue non prise en charge : " + ", ".join(LEAGUES_BY_CODE))
    return league


def _parse_match_date(value: str) -> str:
    raw = str(value or "").strip()
    for fmt in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            pass
    raise FootballDataError(f"Date de match Football-Data illisible : {raw!r}")


def _clean_row(row: dict[str | None, Any]) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for key, value in row.items():
        if key is None:
            continue
        name = str(key).strip().lstrip("\ufeffï»¿")
        raw = str(value).strip() if value is not None else ""
        result[name] = raw if raw else None
    return result


def _match_external_id(
    league: FootballDataLeague, season: str, row: dict[str, str | None]
) -> str:
    match_date = _parse_match_date(row.get("Date") or "")
    home = (row.get("HomeTeam") or "").strip()
    away = (row.get("AwayTeam") or "").strip()
    if not home or not away:
        raise FootballDataError("Ligne sans équipe à domicile ou à l'extérieur.")
    time_value = (row.get("Time") or "").strip()
    identity = "\\0".join(
        (league.code, season, match_date, home.casefold(), away.casefold(), time_value)
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    return f"{league.code}:{season}:{match_date}:{digest}"


def _columns_by_prefix(fieldnames: list[str], prefixes: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        field
        for field in fieldnames
        if any(field.casefold().startswith(prefix.casefold()) for prefix in prefixes)
    )


class FootballDataClient:
    """Client CSV public et lent ; pas de retry, respect explicite des 404/429."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
        transport: httpx.BaseTransport | None = None,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        if timeout_seconds <= 0 or min_interval_seconds < 0.5:
            raise ValueError("Timeout ou cadence invalide.")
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
                "User-Agent": "MatchIQ/4.0 (football analytics personal research)",
                "Accept": "text/csv,text/plain,*/*",
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "FootballDataClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def fetch_season(
        self,
        league: FootballDataLeague,
        season_code: str,
    ) -> tuple[list[dict[str, str | None]] | None, str, str | None, tuple[str, ...]]:
        season = validate_season_code(season_code)
        url = f"{BASE_URL}/{season}/{league.code}.csv"
        now = self._clock()
        if self._last_request_at is not None:
            wait = self.min_interval_seconds - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
        self._last_request_at = self._clock()

        try:
            response = self._client.get(url)
            if response.status_code == 404:
                return None, url, None, ()
            if response.status_code == 429:
                raise FootballDataError(
                    "Football-Data a renvoyé HTTP 429; arrêt sans retry."
                )
            response.raise_for_status()
        except FootballDataError:
            raise
        except httpx.HTTPError as exc:
            raise FootballDataError(
                f"Échec du téléchargement Football-Data ({league.code}/{season}): "
                f"{type(exc).__name__}"
            ) from exc

        content = response.content
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = content.decode("cp1252")
            except UnicodeDecodeError as exc:
                raise FootballDataError("Encodage CSV Football-Data non pris en charge.") from exc

        reader = csv.DictReader(io.StringIO(text))
        fieldnames = [str(name).strip().lstrip("\\ufeff") for name in (reader.fieldnames or [])]
        missing = REQUIRED_COLUMNS - set(fieldnames)
        if not fieldnames or missing:
            raise FootballDataError(
                f"En-tête CSV incorrect pour {league.code}/{season}; "
                f"colonnes manquantes: {sorted(missing)}"
            )

        rows: list[dict[str, str | None]] = []
        for line_number, raw in enumerate(reader, start=2):
            row = _clean_row(raw)
            if not any(value is not None for value in row.values()):
                continue
            try:
                _match_external_id(league, season, row)
            except FootballDataError as exc:
                raise FootballDataError(
                    f"{league.code}/{season}, ligne {line_number}: {exc}"
                ) from exc
            rows.append(row)
        return rows, url, hashlib.sha256(content).hexdigest(), tuple(fieldnames)


def collect_league_season(
    client: FootballDataClient,
    store: StagingStore,
    *,
    league_code: str,
    season_code: str,
) -> FootballDataReport:
    league = resolve_league(league_code)
    season = validate_season_code(season_code)
    rows, source_url, file_sha, fieldnames = client.fetch_season(league, season)
    published = rows is not None
    rows = rows or []
    run_id = store.start_run(
        source=SOURCE,
        source_url=source_url,
        license_id=LICENSE_ID,
        attribution=ATTRIBUTION,
        metadata={
            "league_code": league.code,
            "league_name": league.label,
            "country": league.country,
            "season_code": season,
            "published": published,
            "usage_restriction": "personal_noncommercial_only_review_upstream_terms",
            "notes_url": NOTES_URL,
        },
    )
    inserted = duplicated = 0
    odds_columns = _columns_by_prefix(
        list(fieldnames),
        ("B365", "BW", "IW", "PS", "WH", "VC", "Bb", "Max", "Avg", "BF", "1XB", "P", "AH", "OU"),
    )
    stat_columns = _columns_by_prefix(
        list(fieldnames),
        ("HS", "AS", "HST", "AST", "HF", "AF", "HC", "AC", "HY", "AY", "HR", "AR", "Referee", "Attendance"),
    )
    try:
        observations = [
            Observation(
                dataset="historical_results_odds",
                external_id=_match_external_id(league, season, row),
                source_url=source_url,
                payload={
                    "league_code": league.code,
                    "league_name": league.label,
                    "country": league.country,
                    "season_code": season,
                    "date_iso": _parse_match_date(row.get("Date") or ""),
                    "source": SOURCE,
                    "raw_columns": row,
                },
            )
            for row in rows
        ]
        observations.append(
            Observation(
                dataset="file_manifests",
                external_id=f"{league.code}:{season}",
                source_url=source_url,
                payload={
                    "published": published,
                    "file_sha256": file_sha,
                    "row_count": len(rows),
                    "columns": list(fieldnames),
                    "odds_columns": list(odds_columns),
                    "statistics_columns": list(stat_columns),
                    "notes_url": NOTES_URL,
                },
            )
        )
        counts = store.save_observations(
            run_id, source=SOURCE, license_id=LICENSE_ID,
            attribution=ATTRIBUTION, observations=observations,
        )
        inserted += counts.inserted
        duplicated += counts.duplicates
        store.finish_run(run_id, status="completed" if published else "partial")
    except Exception as exc:
        store.finish_run(
            run_id, status="failed", error=f"{type(exc).__name__}: {exc}"
        )
        raise

    return FootballDataReport(
        run_id=run_id,
        league_code=league.code,
        league_name=league.label,
        season_code=season,
        published=published,
        rows_seen=len(rows),
        observations_inserted=inserted,
        observations_duplicated=duplicated,
        odds_columns_present=odds_columns,
        statistics_columns_present=stat_columns,
        source_url=source_url,
        staging_path=str(store.path),
    )
