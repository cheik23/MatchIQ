from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

BASE_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer"
USER_AGENT = "MatchIQ-local/0.4"

# Compétitions prises en charge par les endpoints publics ESPN.
# La présence d'un code ne garantit pas que chaque saison contienne des matchs.
ESPN_LEAGUES: dict[str, str] = {
    "eng.1": "Europe · Premier League",
    "eng.2": "Europe · Championship anglais",
    "eng.3": "Europe · League One anglaise",
    "eng.fa": "Europe · FA Cup",
    "esp.1": "Europe · La Liga",
    "esp.2": "Europe · LaLiga 2",
    "esp.copa_del_rey": "Europe · Coupe du Roi",
    "ger.1": "Europe · Bundesliga",
    "ger.2": "Europe · 2. Bundesliga",
    "ger.dfb_pokal": "Europe · DFB-Pokal",
    "ita.1": "Europe · Serie A",
    "ita.2": "Europe · Serie B",
    "ita.coppa_italia": "Europe · Coupe d’Italie",
    "fra.1": "Europe · Ligue 1",
    "fra.2": "Europe · Ligue 2",
    "fra.coupe_de_france": "Europe · Coupe de France",
    "uefa.champions": "Europe · Ligue des champions",
    "uefa.europa": "Europe · Ligue Europa",
    "uefa.europa.conf": "Europe · Ligue Conférence",
    "ned.1": "Europe · Eredivisie",
    "ned.2": "Europe · Eerste Divisie",
    "por.1": "Europe · Liga Portugal",
    "bel.1": "Europe · Pro League belge",
    "sco.1": "Europe · Premiership écossaise",
    "tur.1": "Europe · Süper Lig turque",
    "aut.1": "Europe · Bundesliga autrichienne",
    "gre.1": "Europe · Super League grecque",
    "den.1": "Europe · Superliga danoise",
    "nor.1": "Europe · Eliteserien norvégienne",
    "swe.1": "Europe · Allsvenskan suédoise",
    "usa.1": "Amérique du Nord · MLS",
    "mex.1": "Amérique du Nord · Liga MX",
    "bra.1": "Amérique du Sud · Brasileirão",
    "arg.1": "Amérique du Sud · Argentine",
    "jpn.1": "Asie · J.League",
    "ksa.1": "Asie · Saudi Pro League",
    "chn.1": "Asie · Chinese Super League",
    "aus.1": "Océanie · A-League Men",
}


def _score(value: Any) -> int | None:
    try:
        if value is None or str(value).strip() == "":
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _normalize_event(
    event: dict[str, Any],
    code: str,
    competition_name: str,
    start_day: date,
    end_day: date,
) -> dict[str, Any] | None:
    event_id = str(event.get("id") or "").strip()
    raw_date = event.get("date")
    if not event_id or not raw_date:
        return None

    try:
        kickoff_dt = datetime.fromisoformat(
            str(raw_date).replace("Z", "+00:00")
        )
        if kickoff_dt.tzinfo is None:
            kickoff_dt = kickoff_dt.replace(tzinfo=timezone.utc)
        kickoff_dt = kickoff_dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None

    if not start_day <= kickoff_dt.date() <= end_day:
        return None

    competitions = event.get("competitions") or []
    if not competitions or not isinstance(competitions[0], dict):
        return None
    competition = competitions[0]
    competitors = competition.get("competitors") or []

    home = next(
        (c for c in competitors if c.get("homeAway") == "home"), None
    )
    away = next(
        (c for c in competitors if c.get("homeAway") == "away"), None
    )
    if home is None or away is None:
        if len(competitors) < 2:
            return None
        home, away = competitors[0], competitors[1]

    home_name = str((home.get("team") or {}).get("displayName") or "").strip()
    away_name = str((away.get("team") or {}).get("displayName") or "").strip()
    if not home_name or not away_name:
        return None

    event_status = event.get("status") or {}
    status_type = event_status.get("type") or {}
    state = str(status_type.get("state") or "").strip().lower()

    completed_value = status_type.get("completed")
    espn_completed = (
        completed_value if isinstance(completed_value, bool) else None
    )

    # ESPN peut fournir un score pendant un match en cours.
    # Seul un statut explicitement terminé autorise l'utilisation
    # des scores comme résultat final.
    event_is_future = kickoff_dt > datetime.now(timezone.utc)
    has_final_score = (
        state == "post"
        and espn_completed is True
        and not event_is_future
    )

    return {
        "id": f"espn-{code}-{event_id}",
        "competition": competition_name,
        "home_team": home_name,
        "away_team": away_name,
        "kickoff": kickoff_dt.isoformat(),
        "espn_status": state or "unknown",
        "espn_completed": espn_completed,
        "home_score": _score(home.get("score")) if has_final_score else None,
        "away_score": _score(away.get("score")) if has_final_score else None,
        "data_source": "espn",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _fetch_one_league(
    code: str,
    competition_label: str,
    start_day: date,
    end_day: date,
) -> tuple[list[dict[str, Any]], str | None]:
    url = f"{BASE_URL}/{code}/scoreboard"
    events_by_id: dict[str, dict[str, Any]] = {}

    try:
        with httpx.Client(
            timeout=9,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            response = client.get(
                url,
                params={
                    "dates": (
                        f"{start_day:%Y%m%d}-{end_day:%Y%m%d}"
                    )
                },
            )

            if response.status_code == 400:
                # Certains endpoints ESPN n'acceptent pas une plage.
                # On retente alors chaque jour individuellement.
                for offset in range((end_day - start_day).days + 1):
                    day = start_day + timedelta(days=offset)
                    try:
                        daily = client.get(
                            url, params={"dates": f"{day:%Y%m%d}"}
                        )
                        daily.raise_for_status()
                        payload = daily.json()
                        for event in payload.get("events", []):
                            if isinstance(event, dict) and event.get("id"):
                                events_by_id[str(event["id"])] = event
                    except (httpx.HTTPError, ValueError):
                        continue
            else:
                response.raise_for_status()
                payload = response.json()
                for event in payload.get("events", []):
                    if isinstance(event, dict) and event.get("id"):
                        events_by_id[str(event["id"])] = event

            # Dernier repli : scoreboard public sans paramètre de date.
            # Les dates seront toujours vérifiées lors de la normalisation.
            if not events_by_id:
                try:
                    current = client.get(url)
                    current.raise_for_status()
                    payload = current.json()
                    for event in payload.get("events", []):
                        if isinstance(event, dict) and event.get("id"):
                            events_by_id[str(event["id"])] = event
                except (httpx.HTTPError, ValueError):
                    pass

    except (httpx.HTTPError, ValueError) as exc:
        return [], f"{code}: {type(exc).__name__}: {exc}"

    matches: dict[str, dict[str, Any]] = {}
    for event in events_by_id.values():
        row = _normalize_event(
            event, code, competition_label, start_day, end_day
        )
        if row:
            matches[row["id"]] = row

    return list(matches.values()), None


def fetch_espn_results(start_day: date, end_day: date) -> dict[str, Any]:
    """Récupère uniquement les résultats terminés d'une fenêtre passée.

    Aucun score n'est retenu sans statut ESPN `post` et `completed=true`.
    La fenêtre est limitée à 45 jours pour éviter un balayage non borné.
    """
    if end_day < start_day:
        raise ValueError("end_day doit être postérieure à start_day.")
    if (end_day - start_day).days + 1 > 45:
        raise ValueError("La fenêtre ESPN est limitée à 45 jours.")
    today = datetime.now(timezone.utc).date()
    if end_day > today:
        raise ValueError("Les résultats ESPN ne peuvent pas inclure une date future.")

    results: dict[str, list[dict[str, Any]]] = {}
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {
            pool.submit(_fetch_one_league, code, label, start_day, end_day): code
            for code, label in ESPN_LEAGUES.items()
        }
        for future, code in [(f, futures[f]) for f in futures]:
            try:
                rows, error = future.result()
                results[code] = rows
                if error:
                    failures.append(error)
            except Exception as exc:
                results[code] = []
                failures.append(f"{code}: {type(exc).__name__}")

    unique: dict[str, dict[str, Any]] = {}
    for rows in results.values():
        for row in rows:
            if row.get("home_score") is None or row.get("away_score") is None:
                continue
            if str(row.get("espn_status") or "").lower() != "post":
                continue
            unique[row["id"]] = row

    items = sorted(unique.values(), key=lambda x: x["kickoff"])
    return {
        "items": items,
        "matches_found": len(items),
        "competitions_processed": len(ESPN_LEAGUES) - len(failures),
        "competitions_requested": len(ESPN_LEAGUES),
        "failures": failures,
        "window_start": start_day.isoformat(),
        "window_end": end_day.isoformat(),
        "source": "ESPN public scoreboard",
        "note": "Seuls les événements avec statut post et completed=true sont conservés.",
    }


def fetch_espn_fixtures(days_ahead: int = 30) -> dict[str, Any]:
    """Charge les calendriers disponibles pour les sept prochains jours."""
    days_ahead = max(1, min(int(days_ahead), 30))
    start_day = datetime.now(timezone.utc).date()
    end_day = start_day + timedelta(days=days_ahead - 1)

    results: dict[str, list[dict[str, Any]]] = {}
    failures: list[str] = []

    # Concurrence limitée pour ne pas lancer 14 requêtes simultanément.
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {
            pool.submit(
                _fetch_one_league,
                code,
                label,
                start_day,
                end_day,
            ): code
            for code, label in ESPN_LEAGUES.items()
        }
        for future, code in [(f, futures[f]) for f in futures]:
            try:
                rows, error = future.result()
                results[code] = rows
                if error:
                    failures.append(error)
            except Exception as exc:
                results[code] = []
                failures.append(f"{code}: {type(exc).__name__}")

    unique: dict[str, dict[str, Any]] = {}
    for rows in results.values():
        for row in rows:
            unique[row["id"]] = row

    items = sorted(unique.values(), key=lambda x: x["kickoff"])
    return {
        "items": items,
        "matches_found": len(items),
        "competitions_processed": len(ESPN_LEAGUES) - len(failures),
        "competitions_requested": len(ESPN_LEAGUES),
        "failures": failures,
        "window_start": start_day.isoformat(),
        "window_end": end_day.isoformat(),
        "source": "ESPN public scoreboard",
    }
