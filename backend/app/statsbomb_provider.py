"""Accès à StatsBomb Open Data et calculs descriptifs sur les événements."""

from functools import lru_cache
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import json
import math

BASE_URL = "https://raw.githubusercontent.com/hudl/open-data/master/data"
SOURCE_NAME = "StatsBomb Open Data"
SOURCE_URL = "https://github.com/hudl/open-data"


class StatsBombProviderError(RuntimeError):
    """Erreur d'accès ou de lecture des données StatsBomb."""


class StatsBombNotFound(StatsBombProviderError):
    """Le fichier demandé n'existe pas dans le jeu de données public."""


def _positive_id(value, label):
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise StatsBombProviderError(f"{label} doit être un identifiant numérique.")
    if result <= 0:
        raise StatsBombProviderError(f"{label} doit être un entier positif.")
    return result


@lru_cache(maxsize=96)
def _load_json(relative_path):
    url = f"{BASE_URL}/{relative_path}"
    request = Request(
        url,
        headers={
            "User-Agent": "MatchIQ/1.0",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            payload = response.read()
    except HTTPError as exc:
        if exc.code == 404:
            raise StatsBombNotFound(
                f"Fichier absent de StatsBomb Open Data : {relative_path}"
            ) from exc
        raise StatsBombProviderError(
            f"StatsBomb a répondu HTTP {exc.code}."
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise StatsBombProviderError(
            f"Impossible de joindre StatsBomb Open Data : {exc}"
        ) from exc

    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StatsBombProviderError(
            f"Réponse JSON invalide pour {relative_path}."
        ) from exc


def fetch_competitions():
    """Liste les compétitions et saisons effectivement présentes dans le dépôt."""
    rows = _load_json("competitions.json")
    if not isinstance(rows, list):
        raise StatsBombProviderError("Catalogue de compétitions au format inattendu.")

    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        items.append({
            "competition_id": row.get("competition_id"),
            "season_id": row.get("season_id"),
            "competition_name": row.get("competition_name"),
            "country_name": row.get("country_name"),
            "competition_gender": row.get("competition_gender"),
            "competition_youth": row.get("competition_youth"),
            "competition_international": row.get("competition_international"),
            "season_name": row.get("season_name"),
            "match_updated": row.get("match_updated"),
            "match_available_360": row.get("match_available_360"),
            "match_updated_360": row.get("match_updated_360"),
        })

    items.sort(key=lambda x: (
        str(x.get("competition_name") or ""),
        str(x.get("season_name") or ""),
    ))
    return {
        "source": SOURCE_NAME,
        "source_url": SOURCE_URL,
        "count": len(items),
        "items": items,
    }


def _team_name(team):
    if not isinstance(team, dict):
        return "Équipe inconnue"
    return str(team.get("name") or team.get("team_name") or "Équipe inconnue")


def _team_id(team):
    if not isinstance(team, dict):
        return None
    return team.get("id", team.get("team_id"))


def fetch_matches(competition_id, season_id):
    """Liste les matchs d'une compétition et d'une saison du dépôt public."""
    competition_id = _positive_id(competition_id, "competition_id")
    season_id = _positive_id(season_id, "season_id")

    rows = _load_json(f"matches/{competition_id}/{season_id}.json")
    if not isinstance(rows, list):
        raise StatsBombProviderError("Catalogue de matchs au format inattendu.")

    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        home = row.get("home_team") or {}
        away = row.get("away_team") or {}
        items.append({
            "match_id": row.get("match_id"),
            "match_date": row.get("match_date"),
            "kick_off": row.get("kick_off"),
            "match_week": row.get("match_week"),
            "competition_stage": (
                row.get("competition_stage", {}).get("name")
                if isinstance(row.get("competition_stage"), dict) else None
            ),
            "home_team": home.get("home_team_name", home.get("name")),
            "away_team": away.get("away_team_name", away.get("name")),
            "home_score": row.get("home_score"),
            "away_score": row.get("away_score"),
            "stadium": (
                row.get("stadium", {}).get("name")
                if isinstance(row.get("stadium"), dict) else None
            ),
            "has_360_data": bool(row.get("match_available_360")),
        })

    items.sort(
        key=lambda x: (
            str(x.get("match_date") or ""),
            str(x.get("kick_off") or ""),
        ),
        reverse=True,
    )
    return {
        "source": SOURCE_NAME,
        "source_url": SOURCE_URL,
        "competition_id": competition_id,
        "season_id": season_id,
        "count": len(items),
        "items": items,
    }


def _new_team(team):
    return {
        "team_id": _team_id(team),
        "team_name": _team_name(team),
        "events": 0,
        "shots": 0,
        "shots_on_target": 0,
        "goals_from_shot_events": 0,
        "xg_total": 0.0,
        "xg_count": 0,
        "passes_attempted": 0,
        "passes_completed": 0,
        "pass_length_total": 0.0,
        "pass_length_count": 0,
        "carries": 0,
        "pressures": 0,
        "ball_recoveries": 0,
        "interceptions": 0,
        "clearances": 0,
        "duels": 0,
        "tackles": 0,
        "_possession_ids": set(),
    }


def _new_player(team, player):
    player = player if isinstance(player, dict) else {}
    name = player.get("name") or player.get("player_name") or "Joueur inconnu"
    return {
        "player_id": player.get("id", player.get("player_id")),
        "player_name": str(name),
        "team_id": _team_id(team),
        "team_name": _team_name(team),
        "positions": set(),
        "shots": 0,
        "shots_on_target": 0,
        "goals_from_shot_events": 0,
        "xg_total": 0.0,
        "xg_count": 0,
        "passes_attempted": 0,
        "passes_completed": 0,
        "pass_length_total": 0.0,
        "pass_length_count": 0,
        "carries": 0,
        "pressures": 0,
        "ball_recoveries": 0,
        "interceptions": 0,
        "clearances": 0,
        "duels": 0,
        "tackles": 0,
    }


def _id_key(value, fallback):
    return str(value) if value is not None else str(fallback)


def _finalize_stats(row, team=False):
    result = dict(row)
    if team:
        possession_ids = result.pop("_possession_ids", set())
        result["possessions_observed"] = len(possession_ids)

    xg_total = result.pop("xg_total", 0.0)
    xg_count = result.pop("xg_count", 0)
    result["xg"] = round(xg_total, 3) if xg_count else None
    result["xg_shots_with_value"] = xg_count

    length_total = result.pop("pass_length_total", 0.0)
    length_count = result.pop("pass_length_count", 0)
    result["average_pass_length_raw_units"] = (
        round(length_total / length_count, 2) if length_count else None
    )
    attempted = result.get("passes_attempted", 0)
    completed = result.get("passes_completed", 0)
    result["pass_completion_percentage"] = (
        round(completed * 100.0 / attempted, 1) if attempted else None
    )
    if "positions" in result:
        result["positions"] = sorted(result["positions"])
    return result


def analyze_events(match_id, events, lineups=None):
    """
    Calcule des indicateurs descriptifs à partir des événements fournis.
    Les buts issus des tirs ne sont volontairement pas présentés comme le
    score officiel : les buts contre son camp et certaines exceptions peuvent
    nécessiter un traitement spécifique.
    """
    match_id = _positive_id(match_id, "match_id")
    if not isinstance(events, list):
        raise StatsBombProviderError("Les événements du match ne sont pas une liste.")

    teams = {}
    players = {}
    event_types = {}
    shots = []
    possession_owners = {}

    def ensure_team(team_obj):
        tid = _team_id(team_obj)
        name = _team_name(team_obj)
        key = (str(tid) if tid is not None else "", name)
        if key not in teams:
            teams[key] = _new_team(team_obj)
        return key, teams[key]

    def ensure_player(team_obj, player_obj):
        player_obj = player_obj if isinstance(player_obj, dict) else {}
        team_key, _ = ensure_team(team_obj)
        pid = player_obj.get("id", player_obj.get("player_id"))
        name = player_obj.get("name") or player_obj.get("player_name") or "Joueur inconnu"
        key = (team_key, _id_key(pid, name))
        if key not in players:
            players[key] = _new_player(team_obj, player_obj)
        return players[key]

    # Préremplir les joueurs des compositions, y compris ceux sans événement.
    if isinstance(lineups, list):
        for lineup_team in lineups:
            if not isinstance(lineup_team, dict):
                continue
            team_obj = {
                "id": lineup_team.get("team_id"),
                "name": lineup_team.get("team_name"),
            }
            lineup = lineup_team.get("lineup")
            if not isinstance(lineup, list):
                continue
            for person in lineup:
                if not isinstance(person, dict):
                    continue
                player_row = ensure_player(team_obj, person)
                positions = person.get("positions") or []
                for position in positions:
                    if isinstance(position, dict) and position.get("position"):
                        player_row["positions"].add(str(position["position"]))

    on_target_outcomes = {
        "goal", "saved", "saved to post", "saved off target"
    }

    for event in events:
        if not isinstance(event, dict):
            continue
        type_obj = event.get("type") or {}
        event_type = type_obj.get("name", "Unknown") if isinstance(type_obj, dict) else str(type_obj)
        event_types[event_type] = event_types.get(event_type, 0) + 1

        team_obj = event.get("team")
        team_key = None
        team_row = None
        player_row = None
        if isinstance(team_obj, dict):
            team_key, team_row = ensure_team(team_obj)
            team_row["events"] += 1
            if isinstance(event.get("player"), dict):
                player_row = ensure_player(team_obj, event["player"])

        possession = event.get("possession")
        possession_team = event.get("possession_team")
        if possession is not None and isinstance(possession_team, dict):
            _, possession_row = ensure_team(possession_team)
            possession_row["_possession_ids"].add(str(possession))

        if event_type == "Pass":
            pass_obj = event.get("pass") or {}
            if team_row is not None:
                team_row["passes_attempted"] += 1
            if player_row is not None:
                player_row["passes_attempted"] += 1

            outcome = pass_obj.get("outcome") if isinstance(pass_obj, dict) else None
            outcome_name = (
                outcome.get("name", "").lower()
                if isinstance(outcome, dict) else ""
            )
            completed = not outcome or outcome_name in {"complete", "success"}
            if completed:
                if team_row is not None:
                    team_row["passes_completed"] += 1
                if player_row is not None:
                    player_row["passes_completed"] += 1

            start = event.get("location")
            end = pass_obj.get("end_location") if isinstance(pass_obj, dict) else None
            if (
                isinstance(start, list) and len(start) >= 2
                and isinstance(end, list) and len(end) >= 2
            ):
                try:
                    length = math.hypot(float(end[0]) - float(start[0]),
                                        float(end[1]) - float(start[1]))
                    if team_row is not None:
                        team_row["pass_length_total"] += length
                        team_row["pass_length_count"] += 1
                    if player_row is not None:
                        player_row["pass_length_total"] += length
                        player_row["pass_length_count"] += 1
                except (ValueError, TypeError):
                    pass

        counter_by_type = {
            "Carry": "carries",
            "Pressure": "pressures",
            "Ball Recovery": "ball_recoveries",
            "Interception": "interceptions",
            "Clearance": "clearances",
            "Duel": "duels",
        }
        counter = counter_by_type.get(event_type)
        if counter:
            if team_row is not None:
                team_row[counter] += 1
            if player_row is not None:
                player_row[counter] += 1

        if event_type == "Duel":
            duel = event.get("duel") or {}
            duel_type = duel.get("type") or {}
            if isinstance(duel_type, dict) and duel_type.get("name") == "Tackle":
                if team_row is not None:
                    team_row["tackles"] += 1
                if player_row is not None:
                    player_row["tackles"] += 1

        if event_type == "Shot":
            shot_obj = event.get("shot") or {}
            outcome_obj = shot_obj.get("outcome") or {}
            outcome_name = (
                str(outcome_obj.get("name") or "Unknown")
                if isinstance(outcome_obj, dict) else str(outcome_obj)
            )
            raw_xg = shot_obj.get("statsbomb_xg")
            try:
                xg = float(raw_xg) if raw_xg is not None else None
                if xg is not None and not math.isfinite(xg):
                    xg = None
            except (ValueError, TypeError):
                xg = None

            player = event.get("player") or {}
            team_name = _team_name(team_obj)
            minute = event.get("minute")
            second = event.get("second", 0)
            location = event.get("location")
            x = y = None
            if isinstance(location, list) and len(location) >= 2:
                x, y = location[0], location[1]

            shot = {
                "event_id": event.get("id"),
                "period": event.get("period"),
                "minute": minute,
                "second": second,
                "team_name": team_name,
                "player_name": player.get("name") if isinstance(player, dict) else None,
                "outcome": outcome_name,
                "xg": xg,
                "location": [x, y] if x is not None and y is not None else None,
                "body_part": (
                    (shot_obj.get("body_part") or {}).get("name")
                    if isinstance(shot_obj.get("body_part"), dict) else None
                ),
                "technique": (
                    (shot_obj.get("technique") or {}).get("name")
                    if isinstance(shot_obj.get("technique"), dict) else None
                ),
            }
            shots.append(shot)

            if team_row is not None:
                team_row["shots"] += 1
                if outcome_name.lower() in on_target_outcomes:
                    team_row["shots_on_target"] += 1
                if outcome_name.lower() == "goal":
                    team_row["goals_from_shot_events"] += 1
                if xg is not None:
                    team_row["xg_total"] += xg
                    team_row["xg_count"] += 1

            if player_row is not None:
                player_row["shots"] += 1
                if outcome_name.lower() in on_target_outcomes:
                    player_row["shots_on_target"] += 1
                if outcome_name.lower() == "goal":
                    player_row["goals_from_shot_events"] += 1
                if xg is not None:
                    player_row["xg_total"] += xg
                    player_row["xg_count"] += 1

    teams_out = [
        _finalize_stats(row, team=True)
        for row in teams.values()
    ]
    players_out = [
        _finalize_stats(row)
        for row in players.values()
    ]
    teams_out.sort(key=lambda row: row["team_name"])
    players_out.sort(
        key=lambda row: (
            -(row["xg"] if row["xg"] is not None else -1),
            row["team_name"],
            row["player_name"],
        )
    )
    shots.sort(key=lambda row: (
        row["period"] if isinstance(row["period"], int) else 0,
        row["minute"] if isinstance(row["minute"], int) else 0,
        row["second"] if isinstance(row["second"], int) else 0,
    ))

    return {
        "match_id": match_id,
        "source": SOURCE_NAME,
        "source_url": SOURCE_URL,
        "data_kind": "historical_event_data",
        "event_count": len(events),
        "lineups_available": bool(lineups),
        "teams": teams_out,
        "players": players_out,
        "shots": shots[:250],
        "event_type_counts": [
            {"event_type": name, "count": count}
            for name, count in sorted(
                event_types.items(), key=lambda item: (-item[1], item[0])
            )[:25]
        ],
        "limitations": [
            "Le score officiel n'est pas calculé à partir des tirs : "
            "les buts contre son camp et les cas particuliers doivent être traités séparément.",
            "Les indicateurs dépendent des événements disponibles pour ce match.",
            "La longueur des passes est exprimée dans les unités brutes des coordonnées StatsBomb ; "
            "ce n'est pas une distance en mètres.",
            "Ce rapport descriptif ne constitue pas, à lui seul, un modèle prédictif validé.",
        ],
        "attribution": (
            "Données : StatsBomb Open Data. Respecter les conditions du dépôt et "
            "créditer StatsBomb pour toute publication d'analyses fondées sur ces données."
        ),
    }


def fetch_match_analysis(match_id):
    """Télécharge les événements d'un match public puis calcule son rapport."""
    match_id = _positive_id(match_id, "match_id")
    events = _load_json(f"events/{match_id}.json")
    try:
        lineups = _load_json(f"lineups/{match_id}.json")
        if not isinstance(lineups, list):
            lineups = None
    except StatsBombNotFound:
        lineups = None

    return analyze_events(match_id, events, lineups)
