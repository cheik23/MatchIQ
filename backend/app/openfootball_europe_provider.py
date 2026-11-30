"""Importeur historique pour le catalogue JSON OpenFootball Europe.

Source publique : https://openfootball.github.io/europe/
Les résultats sont normalisés sans inventer de scores ni d'heures de coup d'envoi.
"""
from __future__ import annotations

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from backend.app.openfootball_provider import (
    COUNTRIES,
    MAX_WORKERS,
    _openfootball_final_score,
    _request_json,
    _team_key,
)

EUROPE_CATALOG_URL = "https://openfootball.github.io/europe/"
EUROPE_USER_AGENT = "MatchIQ-European-History-Importer/1.0"

# Première vague : premières divisions européennes avec plusieurs saisons publiées.
EUROPE_COMPETITIONS = {
    "greece": {
        "country_key": "gr",
        "code": "gr1",
        "title": "Super League",
    },
    "scotland": {
        "country_key": "sco",
        "code": "sco1",
        "title": "Premiership",
    },
    "switzerland": {
        "country_key": "ch",
        "code": "ch1",
        "title": "Super League",
    },
    "turkey": {
        "country_key": "tr",
        "code": "tr1",
        "title": "Süper Lig",
    },
    "czech-republic": {
        "country_key": "cz",
        "code": "cz1",
        "title": "First League",
    },
    "hungary": {
        "country_key": "hu",
        "code": "hu1",
        "title": "NB I",
    },
    "denmark": {
        "country_key": "dk",
        "code": "dk1",
        "title": "Superligaen",
    },
    "croatia": {
        "country_key": "hr",
        "code": "hr1",
        "title": "HNL",
    },
    "poland": {
        "country_key": "pl",
        "code": "pl1",
        "title": "Ekstraklasa",
    },
    "romania": {
        "country_key": "ro",
        "code": "ro1",
        "title": "Liga I",
    },
    "serbia": {
        "country_key": "rs",
        "code": "rs1",
        "title": "SuperLiga",
    },
    "ukraine": {
        "country_key": "ua",
        "code": "ua1",
        "title": "Premier League",
    },
}

_FILENAME_RE = re.compile(
    r"^(?P<country>[a-z]+(?:-[a-z]+)*)_"
    r"(?P<season>(?:19|20|21)\d{2}(?:-\d{2})?)_"
    r"(?P<code>[a-z0-9-]+)\.json$",
    re.IGNORECASE,
)
_SEASON_RE = re.compile(r"(?:19|20|21)\d{2}(?:-\d{2})?")


class _JsonLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: set[str] = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        if not href:
            return
        url = urljoin(EUROPE_CATALOG_URL, href)
        if urlparse(url).path.lower().endswith(".json"):
            self.links.add(url)


def list_europe_catalog_files() -> list[dict]:
    """Lit l'index public et extrait les fichiers JSON des six compétitions prises en charge."""
    request = Request(
        EUROPE_CATALOG_URL,
        headers={"User-Agent": EUROPE_USER_AGENT, "Accept": "text/html"},
    )
    with urlopen(request, timeout=20) as response:
        html = response.read().decode("utf-8", errors="replace")

    parser = _JsonLinkParser()
    parser.feed(html)

    files = []
    seen = set()
    for url in sorted(parser.links):
        filename = PurePosixPath(urlparse(url).path).name
        match = _FILENAME_RE.fullmatch(filename)
        if not match:
            continue

        country = match.group("country").lower()
        season = match.group("season")
        code = match.group("code").lower()
        config = EUROPE_COMPETITIONS.get(country)

        if not config or config["code"] != code:
            continue

        identity = (country, season, code)
        if identity in seen:
            continue
        seen.add(identity)
        files.append({
            "country": country,
            "season": season,
            "code": code,
            "filename": filename,
            "url": url,
        })

    return files


def normalize_europe_history_match(
    country_slug: str,
    season: str,
    code: str,
    match: dict,
) -> tuple[dict | None, str | None]:
    """Normalise un match historique du catalogue européen."""
    country_slug = str(country_slug).strip().lower()
    code = str(code).strip().lower()
    config = EUROPE_COMPETITIONS.get(country_slug)

    if not config or config["code"] != code:
        return None, "unsupported_competition"

    raw_date = str(match.get("date") or "")[:10]
    try:
        local_day = date.fromisoformat(raw_date)
    except (TypeError, ValueError):
        return None, "invalid_date"

    home = str(match.get("team1") or match.get("home_team") or "").strip()
    away = str(match.get("team2") or match.get("away_team") or "").strip()
    if not home or not away or _team_key(home) == _team_key(away):
        return None, "invalid_teams"

    scores = _openfootball_final_score(match)
    if scores is None:
        return None, "missing_final_score"

    country_name, zone_name = COUNTRIES[config["country_key"]]
    raw_time = str(match.get("time") or "").strip()
    time_match = re.match(r"^(\d{1,2}:\d{2})", raw_time)

    if time_match:
        try:
            parsed_time = datetime.strptime(time_match.group(1), "%H:%M").time()
            local_dt = datetime.combine(
                local_day,
                parsed_time,
                tzinfo=ZoneInfo(zone_name),
            )
            kickoff = local_dt.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            return None, "invalid_time"
    else:
        # Conserver la date seule si le fournisseur ne publie pas l'heure.
        kickoff = local_day.isoformat()

    stable = "|".join((
        country_slug,
        str(season),
        code,
        local_day.isoformat(),
        _team_key(home),
        _team_key(away),
    ))
    history_id = "openfootball-europe-history:" + hashlib.sha1(
        stable.encode("utf-8")
    ).hexdigest()[:24]

    return {
        "id": history_id,
        "competition": f"{country_name} · {config['title']}",
        "home_team": home,
        "away_team": away,
        "kickoff": kickoff,
        "home_score": scores[0],
        "away_score": scores[1],
        "data_source": "openfootball-europe",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }, None


def fetch_openfootball_europe_history(
    seasons: list[str],
    countries: list[str],
) -> dict:
    """Télécharge les saisons demandées, uniquement pour les compétitions autorisées."""
    selected_seasons = list(dict.fromkeys(str(x).strip() for x in seasons))
    selected_countries = list(dict.fromkeys(
        str(x).strip().lower() for x in countries
    ))

    if not selected_seasons:
        raise ValueError("Au moins une saison est nécessaire.")
    if not selected_countries:
        raise ValueError("Au moins un pays est nécessaire.")

    for season in selected_seasons:
        if not _SEASON_RE.fullmatch(season):
            raise ValueError(f"Format de saison invalide : {season}")

    unknown = [
        country for country in selected_countries
        if country not in EUROPE_COMPETITIONS
    ]
    if unknown:
        raise ValueError(
            "Pays non pris en charge pour cette première vague : "
            + ", ".join(unknown)
        )

    catalog = list_europe_catalog_files()
    requested_files = [
        item for item in catalog
        if item["country"] in selected_countries
        and item["season"] in selected_seasons
    ]

    found = {
        (item["country"], item["season"])
        for item in requested_files
    }
    missing_combinations = [
        f"{country}/{season}_{EUROPE_COMPETITIONS[country]['code']}.json"
        for country in selected_countries
        for season in selected_seasons
        if (country, season) not in found
    ]

    rows = []
    failures = []
    raw_matches = 0
    skipped_no_score = 0
    skipped_invalid = 0
    successful_files = 0

    def download(item):
        return item, _request_json(item["url"])

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, 8)) as pool:
        futures = [pool.submit(download, item) for item in requested_files]

        for future in as_completed(futures):
            try:
                item, payload = future.result()
            except Exception as exc:
                failures.append({
                    "country": "unknown",
                    "season": "unknown",
                    "error": f"{type(exc).__name__}: {exc}",
                })
                continue

            if not isinstance(payload, dict) or not isinstance(
                payload.get("matches"), list
            ):
                failures.append({
                    "country": item["country"],
                    "season": item["season"],
                    "filename": item["filename"],
                    "error": "Structure JSON inattendue.",
                })
                continue

            successful_files += 1
            for match in payload["matches"]:
                raw_matches += 1
                if not isinstance(match, dict):
                    skipped_invalid += 1
                    continue

                row, reason = normalize_europe_history_match(
                    item["country"],
                    item["season"],
                    item["code"],
                    match,
                )
                if row is None:
                    if reason == "missing_final_score":
                        skipped_no_score += 1
                    else:
                        skipped_invalid += 1
                    continue
                rows.append(row)

    unique_rows = {}
    for row in rows:
        unique_rows.setdefault(row["id"], row)

    return {
        "catalog_files_found": len(catalog),
        "requested_combinations": len(selected_countries) * len(selected_seasons),
        "requested_files": len(requested_files),
        "successful_files": successful_files,
        "raw_matches_received": raw_matches,
        "matches": list(unique_rows.values()),
        "skipped_without_final_score": skipped_no_score,
        "skipped_invalid": skipped_invalid,
        "skipped_duplicate_in_source": len(rows) - len(unique_rows),
        "missing_combinations": missing_combinations,
        "failures": failures[:50],
        "countries": selected_countries,
        "seasons": selected_seasons,
    }
