from __future__ import annotations

"""OpenFootball public-domain match-calendar importer for MatchIQ.

Data source: https://github.com/openfootball/football.json (CC0/public domain).
Only fixtures with a published kickoff time are emitted. Dates without a time are
reported separately rather than inventing a kickoff that could mislead analyses.
"""

import hashlib
import json
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timedelta, timezone
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo

GITHUB_CONTENTS = "https://api.github.com/repos/openfootball/football.json/contents/{season}?ref=master"
RAW_BASE = "https://raw.githubusercontent.com/openfootball/football.json/master"
PARIS = ZoneInfo("Europe/Paris")
USER_AGENT = "MatchIQ-openfootball-calendar/1.0 (public-data importer)"
MAX_COMPETITION_FILES = 120
MAX_WORKERS = 8

# OpenFootball filenames use short country/competition prefixes. Timezone is
# needed because the feed's kickoff times are local to the competition country.
COUNTRIES = {
    "en": ("Angleterre", "Europe/London"),
    "de": ("Allemagne", "Europe/Berlin"),
    "es": ("Espagne", "Europe/Madrid"),
    "it": ("Italie", "Europe/Rome"),
    "fr": ("France", "Europe/Paris"),
    "nl": ("Pays-Bas", "Europe/Amsterdam"),
    "pt": ("Portugal", "Europe/Lisbon"),
    "be": ("Belgique", "Europe/Brussels"),
    "sco": ("Écosse", "Europe/London"),
    "tr": ("Turquie", "Europe/Istanbul"),
    "gr": ("Grèce", "Europe/Athens"),
    "at": ("Autriche", "Europe/Vienna"),
    "ch": ("Suisse", "Europe/Zurich"),
    "pl": ("Pologne", "Europe/Warsaw"),
    "cz": ("Tchéquie", "Europe/Prague"),
    "dk": ("Danemark", "Europe/Copenhagen"),
    "se": ("Suède", "Europe/Stockholm"),
    "no": ("Norvège", "Europe/Oslo"),
    "fi": ("Finlande", "Europe/Helsinki"),
    "ru": ("Russie", "Europe/Moscow"),
    "ro": ("Roumanie", "Europe/Bucharest"),
    "ua": ("Ukraine", "Europe/Kyiv"),
    "hr": ("Croatie", "Europe/Zagreb"),
    "rs": ("Serbie", "Europe/Belgrade"),
    "ba": ("Bosnie-Herzégovine", "Europe/Sarajevo"),
    "hu": ("Hongrie", "Europe/Budapest"),
    "ie": ("Irlande", "Europe/Dublin"),
    "is": ("Islande", "Atlantic/Reykjavik"),
    "br": ("Brésil", "America/Sao_Paulo"),
    "ar": ("Argentine", "America/Argentina/Buenos_Aires"),
    "uy": ("Uruguay", "America/Montevideo"),
    "cl": ("Chili", "America/Santiago"),
    "co": ("Colombie", "America/Bogota"),
    "mx": ("Mexique", "America/Mexico_City"),
    "us": ("États-Unis", "America/New_York"),
    "ca": ("Canada", "America/Toronto"),
    "jp": ("Japon", "Asia/Tokyo"),
    "kr": ("Corée du Sud", "Asia/Seoul"),
    "cn": ("Chine", "Asia/Shanghai"),
    "au": ("Australie", "Australia/Sydney"),
    "in": ("Inde", "Asia/Kolkata"),
    "sa": ("Arabie saoudite", "Asia/Riyadh"),
    "za": ("Afrique du Sud", "Africa/Johannesburg"),
    "ng": ("Nigeria", "Africa/Lagos"),
    "gh": ("Ghana", "Africa/Accra"),
    "eg": ("Égypte", "Africa/Cairo"),
    "ma": ("Maroc", "Africa/Casablanca"),
    "tn": ("Tunisie", "Africa/Tunis"),
    "dz": ("Algérie", "Africa/Algiers"),
    "int": ("International", "UTC"),
    "worldcup": ("International", "UTC"),
    "fifa": ("International", "UTC"),
}

KNOWN_COMPETITIONS = {
    "en.1": "Premier League", "en.2": "Championship",
    "en.3": "League One", "en.4": "League Two",
    "de.1": "Bundesliga", "de.2": "2. Bundesliga", "de.3": "3. Liga",
    "es.1": "La Liga", "es.2": "Segunda División",
    "it.1": "Serie A", "it.2": "Serie B",
    "fr.1": "Ligue 1", "fr.2": "Ligue 2",
    "nl.1": "Eredivisie", "pt.1": "Primeira Liga",
    "br.1": "Brasileirão Série A", "ar.1": "Primera División argentina",
    "us.1": "MLS", "mx.1": "Liga MX", "jp.1": "J1 League",
}


def _request_json(url: str):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json, application/json"},
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response)


def _current_seasons(today: date) -> list[str]:
    if today.month >= 7:
        next_year = (today.year + 1) % 100
        northern = f"{today.year}-{next_year:02d}"
    else:
        prior_year = today.year - 1
        northern = f"{prior_year}-{today.year % 100:02d}"
    # Some competitions follow a calendar year instead of a northern-hemisphere season.
    return [northern, str(today.year)]


def _list_json_files(season: str) -> tuple[list[str], str | None]:
    try:
        content = _request_json(GITHUB_CONTENTS.format(season=season))
        names = [
            item["name"] for item in content
            if item.get("type") == "file"
            and item.get("name", "").lower().endswith(".json")
            and item.get("name", "").lower() not in {"package.json"}
        ]
        # Put known top-flight competitions first, then scan remaining available files.
        names.sort(key=lambda n: (0 if PurePosixPath(n).stem in KNOWN_COMPETITIONS else 1, n.lower()))
        return names, None
    except Exception as exc:
        return [], f"Catalogue {season}: {type(exc).__name__}: {exc}"


def _country_for_file(filename: str) -> tuple[str, str, str]:
    stem = PurePosixPath(filename).stem.lower()
    code = stem.split(".")[0].split("-")[0]
    if code in COUNTRIES:
        country, tz = COUNTRIES[code]
    elif code.startswith("world") or code.startswith("fifa") or code.startswith("int"):
        country, tz = ("International", "UTC")
    else:
        country, tz = ("International / autre", "UTC")
    return code, country, tz


def _competition_name(filename: str, feed_name: str | None) -> str:
    stem = PurePosixPath(filename).stem.lower()
    if stem in KNOWN_COMPETITIONS:
        return KNOWN_COMPETITIONS[stem]
    value = str(feed_name or "").strip()
    value = re.sub(r"\s+(?:19|20)\d{2}(?:[-/]\d{2,4})?\s*$", "", value).strip()
    if value:
        return value
    return stem.replace(".", " ").replace("-", " ").replace("_", " ").title()


def _team_key(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"\b(fc|cf|sc|afc|ac|club|the)\b", " ", value)
    return re.sub(r"[^a-z0-9]+", "", value)


def normalize_fixture(
    filename: str,
    feed_name: str | None,
    match: dict,
    today: date,
    last_day: date,
) -> tuple[dict | None, str | None]:
    """Convert one public JSON fixture; returns (row, skip_reason)."""
    try:
        raw_date = str(match.get("date") or "")[:10]
        local_day = date.fromisoformat(raw_date)
    except (TypeError, ValueError):
        return None, "invalid_date"

    home = str(match.get("team1") or "").strip()
    away = str(match.get("team2") or "").strip()
    if not home or not away or _team_key(home) == _team_key(away):
        return None, "invalid_teams"

    raw_time = str(match.get("time") or "").strip()
    match_time = re.match(r"^(\d{1,2}:\d{2})", raw_time)
    if not match_time:
        if today <= local_day <= last_day:
            return None, "missing_time"
        return None, "outside_window"
    try:
        parsed_time = datetime.strptime(match_time.group(1), "%H:%M").time()
    except ValueError:
        return None, "invalid_time"

    _, country, zone_name = _country_for_file(filename)
    try:
        local_dt = datetime.combine(local_day, parsed_time, tzinfo=ZoneInfo(zone_name))
    except Exception:
        local_dt = datetime.combine(local_day, parsed_time, tzinfo=timezone.utc)
    kickoff_utc = local_dt.astimezone(timezone.utc)
    paris_day = kickoff_utc.astimezone(PARIS).date()
    if not (today <= paris_day <= last_day):
        return None, "outside_window"

    competition_title = _competition_name(filename, feed_name)
    competition = f"{country} · {competition_title}"
    stable = "|".join((PurePosixPath(filename).stem.lower(), local_day.isoformat(), _team_key(home), _team_key(away)))
    fixture_id = "openfootball:" + hashlib.sha1(stable.encode("utf-8")).hexdigest()[:20]
    return {
        "id": fixture_id,
        "competition": competition,
        "home_team": home,
        "away_team": away,
        "kickoff": kickoff_utc.isoformat(),
        "home_score": None,
        "away_score": None,
        "data_source": "openfootball",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }, None


def fetch_openfootball_fixtures(days_ahead: int = 30) -> dict:
    """Fetch current-season fixtures without a key; retain only reliable timed fixtures."""
    today = datetime.now(PARIS).date()
    last_day = today + timedelta(days=max(0, int(days_ahead) - 1))
    files: list[tuple[str, str]] = []
    failures: list[str] = []
    season_results = [_list_json_files(season) for season in _current_seasons(today)]
    for season, (names, error) in zip(_current_seasons(today), season_results):
        if error:
            failures.append(error)
        files.extend((season, name) for name in names)

    # A global safety cap protects the API refresh from unexpected upstream catalog growth.
    files = files[:MAX_COMPETITION_FILES]
    fixtures: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    missing_time = 0
    invalid = 0
    fetched_files = 0
    files_with_window_games: set[str] = set()
    raw_count = 0

    def download(job: tuple[str, str]):
        season, filename = job
        url = f"{RAW_BASE}/{season}/{filename}"
        return season, filename, _request_json(url)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(download, job): job for job in files}
        for future in as_completed(futures):
            season, filename = futures[future]
            try:
                _, _, payload = future.result()
                fetched_files += 1
                feed_name = payload.get("name") if isinstance(payload, dict) else None
                matches = payload.get("matches", []) if isinstance(payload, dict) else []
                if not isinstance(matches, list):
                    invalid += 1
                    continue
                raw_count += len(matches)
                for match in matches:
                    if not isinstance(match, dict):
                        invalid += 1
                        continue
                    row, reason = normalize_fixture(filename, feed_name, match, today, last_day)
                    if reason == "missing_time":
                        missing_time += 1
                    elif reason in {"invalid_date", "invalid_teams", "invalid_time"}:
                        invalid += 1
                    if not row:
                        continue
                    day = row["kickoff"][:10]
                    key = (day, _team_key(row["home_team"]), _team_key(row["away_team"]))
                    if key in seen:
                        continue
                    seen.add(key)
                    fixtures.append(row)
                    files_with_window_games.add(filename)
            except Exception as exc:
                if len(failures) < 25:
                    failures.append(f"{season}/{filename}: {type(exc).__name__}: {exc}")

    fixtures.sort(key=lambda row: (row["kickoff"], row["competition"], row["home_team"]))
    return {
        "source": "OpenFootball (football.json)",
        "window_start": today.isoformat(),
        "window_end": last_day.isoformat(),
        "catalog_files_found": len(season_results[0][0]) + len(season_results[1][0]),
        "files_requested": len(files),
        "files_fetched": fetched_files,
        "competitions_with_matches": len(files_with_window_games),
        "raw_fixtures_scanned": raw_count,
        "fixtures_in_window": len(fixtures),
        "fixtures_missing_time_skipped": missing_time,
        "invalid_fixtures_skipped": invalid,
        "items": fixtures,
        "failures": failures[:25],
        "note": "OpenFootball est un jeu de données communautaire CC0. Seules les rencontres avec une heure publiée sont importées; les heures absentes ne sont jamais inventées.",
    }


# ----- MatchIQ: résultats historiques OpenFootball -----

HISTORY_COMPETITIONS = {
    "en.1": "Premier League",
    "en.3": "League One",
    "en.4": "League Two",
    "de.1": "Bundesliga",
    "de.2": "2. Bundesliga",
    "de.3": "3. Liga",
    "es.1": "La Liga",
    "es.2": "Segunda División",
    "it.1": "Serie A",
    "it.2": "Serie B",
    "fr.1": "Ligue 1",
    "fr.2": "Ligue 2",
    "nl.1": "Eredivisie",
    "pt.1": "Primeira Liga",
    "br.1": "Brasileiro Série A",
}


def _openfootball_final_score(match: dict) -> tuple[int, int] | None:
    """Extrait uniquement le score final, jamais le score à la mi-temps."""
    score = match.get("score")

    if isinstance(score, dict):
        final = score.get("ft")
        if final is None:
            final = score.get("full_time", score.get("fulltime"))
    elif isinstance(score, (list, tuple)):
        # Certaines saisons utilisent directement [buts_domicile, buts_ext].
        final = score
    else:
        final = None

    if isinstance(final, dict):
        home = final.get("team1", final.get("home"))
        away = final.get("team2", final.get("away"))
        final = [home, away]

    if not isinstance(final, (list, tuple)) or len(final) != 2:
        # Compatibilité avec certaines variantes des fichiers.
        home = match.get("score1", match.get("home_score"))
        away = match.get("score2", match.get("away_score"))
        if home is None or away is None:
            return None
        final = [home, away]

    try:
        home_score, away_score = int(final[0]), int(final[1])
    except (TypeError, ValueError, OverflowError):
        return None

    if home_score < 0 or away_score < 0:
        return None
    return home_score, away_score


def normalize_history_match(
    season: str,
    filename: str,
    feed_name: str | None,
    match: dict,
) -> tuple[dict | None, str | None]:
    """Normalise un résultat OpenFootball terminé."""
    raw_date = str(match.get("date") or "")[:10]
    try:
        local_day = date.fromisoformat(raw_date)
    except (TypeError, ValueError):
        return None, "invalid_date"

    home = str(match.get("team1") or match.get("home_team") or "").strip()
    away = str(match.get("team2") or match.get("away_team") or "").strip()
    if not home or not away or _team_key(home) == _team_key(away):
        return None, "invalid_teams"

    result = _openfootball_final_score(match)
    if result is None:
        return None, "missing_final_score"

    stem = PurePosixPath(filename).stem.lower()
    competition_code = stem
    if competition_code not in HISTORY_COMPETITIONS:
        return None, "unsupported_competition"

    country, zone_name = COUNTRIES[competition_code.split(".")[0]]
    competition_title = _competition_name(filename, feed_name)
    competition = f"{country} · {competition_title}"

    raw_time = str(match.get("time") or "").strip()
    time_match = re.match(r"^(\d{1,2}:\d{2})", raw_time)
    if time_match:
        try:
            parsed_time = datetime.strptime(time_match.group(1), "%H:%M").time()
            local_dt = datetime.combine(
                local_day, parsed_time, tzinfo=ZoneInfo(zone_name)
            )
            kickoff = local_dt.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            return None, "invalid_time"
    else:
        # Le flux ne fournit parfois qu'une date : on conserve la date seule
        # au lieu d'inventer une heure de coup d'envoi.
        kickoff = local_day.isoformat()

    stable = "|".join((
        season, competition_code, local_day.isoformat(),
        _team_key(home), _team_key(away),
    ))
    history_id = "openfootball-history:" + hashlib.sha1(
        stable.encode("utf-8")
    ).hexdigest()[:24]

    return {
        "id": history_id,
        "competition": competition,
        "home_team": home,
        "away_team": away,
        "kickoff": kickoff,
        "home_score": result[0],
        "away_score": result[1],
        "data_source": "openfootball",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }, None


def fetch_openfootball_history(
    seasons: list[str],
    competitions: list[str] | None = None,
) -> dict:
    """Importe les scores historiques des compétitions configurées sans clé API."""
    selected_competitions = list(dict.fromkeys(
        str(code).strip().lower()
        for code in (competitions or list(HISTORY_COMPETITIONS))
    ))
    unknown = [
        code for code in selected_competitions
        if code not in HISTORY_COMPETITIONS
    ]
    if unknown:
        raise ValueError(
            "Compétitions non prises en charge : " + ", ".join(unknown)
        )

    selected_seasons = list(dict.fromkeys(str(s).strip() for s in seasons))
    if not selected_seasons:
        raise ValueError("Au moins une saison est nécessaire.")

    for season in selected_seasons:
        if not re.fullmatch(r"(?:19|20|21)\d{2}(?:-\d{2})?", season):
            raise ValueError(f"Format de saison invalide : {season}")

    jobs = [
        (season, f"{code}.json")
        for season in selected_seasons
        for code in selected_competitions
    ]
    rows: list[dict] = []
    failures: list[dict] = []
    skipped_no_score = 0
    skipped_invalid = 0
    successful_files = 0
    raw_matches = 0

    def download(job):
        season, filename = job
        url = f"{RAW_BASE}/{season}/{filename}"
        return season, filename, _request_json(url)

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, 8)) as pool:
        futures = {pool.submit(download, job): job for job in jobs}
        for future in as_completed(futures):
            season, filename = futures[future]
            try:
                _, _, payload = future.result()
                successful_files += 1
            except Exception as exc:
                failures.append({
                    "season": season,
                    "competition": filename.removesuffix(".json"),
                    "error": f"{type(exc).__name__}: {exc}",
                })
                continue

            if not isinstance(payload, dict) or not isinstance(
                payload.get("matches", []), list
            ):
                failures.append({
                    "season": season,
                    "competition": filename.removesuffix(".json"),
                    "error": "Structure JSON inattendue.",
                })
                continue

            feed_name = payload.get("name")
            for match in payload.get("matches", []):
                raw_matches += 1
                if not isinstance(match, dict):
                    skipped_invalid += 1
                    continue

                row, reason = normalize_history_match(
                    season, filename, feed_name, match
                )
                if row is None:
                    if reason == "missing_final_score":
                        skipped_no_score += 1
                    else:
                        skipped_invalid += 1
                    continue
                rows.append(row)

    # Déduplication interne : identifiant stable + clé date/équipes.
    unique_rows: dict[str, dict] = {}
    for row in rows:
        unique_rows.setdefault(row["id"], row)

    return {
        "requested_files": len(jobs),
        "successful_files": successful_files,
        "raw_matches_received": raw_matches,
        "matches": list(unique_rows.values()),
        "skipped_without_final_score": skipped_no_score,
        "skipped_invalid": skipped_invalid,
        "failures": failures,
        "seasons": selected_seasons,
        "competitions": selected_competitions,
    }

