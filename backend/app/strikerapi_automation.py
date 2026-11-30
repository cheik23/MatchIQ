from __future__ import annotations
"""Automatisation StrikerAPI ciblée sur le match choisi dans MatchIQ.

Ce module ne réalise aucun appel réseau lui-même. Il orchestre le callback
cache+budget fourni par main.py et refuse les compétitions non couvertes.
"""
from datetime import datetime, timezone
import re
import unicodedata
from typing import Any, Callable

# Les slugs sont ceux publiés par la documentation officielle StrikerAPI.
# Premier League anglaise = contexte par défaut ; league est donc omis.
LEAGUE_RULES = (
    ("scotland", ("scottish premiership", "scottish premier league")),
    ("mls", ("major league soccer", " mls", "mls ·", "mls -")),
    ("laliga", ("la liga", "laliga", "primera division")),
    ("brazil", ("brasileirao", "brazil serie a", "campeonato brasileiro")),
    ("seriea", ("italian serie a", "serie a tim", "serie a")),
    ("bundesliga", ("1. bundesliga", "german bundesliga", "bundesliga")),
    ("ligue1", ("ligue 1", "ligue1", "france ligue 1")),
    ("ucl", ("champions league", "uefa champions")),
    ("championship", ("efl championship", "english championship", "championship")),
    ("nwsl", ("nwsl", "national women's soccer league")),
    ("ligamx", ("liga mx", "ligamx", "mexican liga")),
    ("uel", ("europa league", "uefa europa")),
    ("uecl", ("conference league", "uefa conference")),
    ("eredivisie", ("eredivisie", "dutch eredivisie")),
    ("primeira", ("primeira liga", "liga portugal", "portuguese primera")),
    ("argentina", ("liga profesional", "argentina liga", "argentine liga")),
)


def _plain(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value or "").casefold())
    raw = "".join(char for char in raw if not unicodedata.combining(char))
    return " " + re.sub(r"[^a-z0-9]+", " ", raw).strip() + " "


def league_for_competition(competition: Any) -> str | None:
    """Retourne le contexte StrikerAPI ou None pour une ligue non couverte."""
    label = _plain(competition)
    if not label.strip():
        return None
    # Ne pas confondre les deuxièmes divisions avec les premières.
    if any(term in label for term in (" la liga 2 ", " segunda division ", " 2 bundesliga ", " bundesliga 2 ")):
        return None
    # Écarter les compétitions de jeunes/féminines hors NWSL plutôt que les
    # rattacher silencieusement à une ligue masculine homonyme.
    women_or_youth = any(x in label for x in (
        " women ", " womens ", " feminino ", " frauen ", " femine ",
        " u21 ", " u20 ", " u19 ", " u18 ", " youth ", " reserve ",
        " reserves ", " b team ",
    ))
    for slug, terms in LEAGUE_RULES:
        if slug == "nwsl":
            if any(term in label for term in terms):
                return slug
            continue
        if women_or_youth:
            continue
        if any(term in label for term in terms):
            return slug
    # Le default de l'API est la Premier League anglaise ; on ne l'utilise
    # que si le libellé identifie clairement l'Angleterre ou cette compétition.
    if " premier league " in label and "scottish" not in label:
        return None
    if " english premier league " in label or " england premier league " in label:
        return None
    return None



def is_english_premier_competition(competition: Any) -> bool:
    """Reconnaît la Premier League anglaise, y compris l'alias ESPN Europe.

    L'alias "Europe · Premier League" est utilisé dans le catalogue ESPN de
    MatchIQ. La reconnaissance reste volontairement stricte pour ne pas
    confondre les Premier Leagues d'autres pays, divisions ou catégories.
    """
    label = _plain(competition)
    if any(term in label for term in (
        "scottish", " women ", " womens ", " youth ", " u21 ",
        " u20 ", " u19 ", " u18 ", " reserve ", " reserves ",
        " premier league 2 ", " u23 ",
    )):
        return False

    normalized = label.strip()
    return normalized in {
        "premier league",
        "english premier league",
        "england premier league",
        "europe premier league",
    }

def _parse_datetime(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _team_key(value: Any) -> str:
    text = _plain(value)
    ignored = {"fc", "cf", "sc", "afc", "ac", "club", "football", "the", "de", "of"}
    key = " ".join(token for token in text.split() if token not in ignored)
    aliases = {
        "paris sg": "paris saint germain", "psg": "paris saint germain",
        "paris st germain": "paris saint germain",
        "inter": "inter milan", "internazionale": "inter milan",
        "man utd": "manchester united", "man united": "manchester united",
        "manchester utd": "manchester united", "man city": "manchester city",
        "bayern munchen": "bayern munich", "atletico de madrid": "atletico madrid",
        "spurs": "tottenham hotspur", "tottenham": "tottenham hotspur",
        "olympique lyonnais": "lyon", "olympique de marseille": "marseille",
        "om": "marseille", "juve": "juventus",
        "brighton": "brighton and hove albion", "newcastle": "newcastle united",
    }
    return aliases.get(key, key)


def _same_fixture(local: dict, source: dict, *, max_hours: float = 4.0) -> bool:
    home = source.get("home") or {}
    away = source.get("away") or {}
    if not isinstance(home, dict) or not isinstance(away, dict):
        return False
    if _team_key(local.get("home_team")) != _team_key(home.get("name")):
        return False
    if _team_key(local.get("away_team")) != _team_key(away.get("name")):
        return False
    local_time = _parse_datetime(local.get("kickoff"))
    source_time = _parse_datetime(source.get("starts_at") or source.get("date"))
    return bool(local_time and source_time and abs((local_time-source_time).total_seconds()) <= max_hours*3600)


def _score_pair(value: dict) -> tuple[int, int] | None:
    try:
        home = int(value.get("home_score"))
        away = int(value.get("away_score"))
        if home < 0 or away < 0:
            return None
        return home, away
    except (TypeError, ValueError, OverflowError):
        return None


def _source_score_pair(game: dict) -> tuple[int, int] | None:
    try:
        home = int((game.get("home") or {}).get("score"))
        away = int((game.get("away") or {}).get("score"))
        if home < 0 or away < 0:
            return None
        return home, away
    except (TypeError, ValueError, OverflowError, AttributeError):
        return None


AUTOMATIC_ENRICHMENT_ENABLED = True


def automatic_enrich_match(
    match: dict,
    call_cached: Callable[[str, dict], tuple[Any, dict, bool, str]],
    *,
    configured: bool,
    include_team_stats: bool = False,
    now: datetime | None = None,
    lookup_game_id: Callable[[dict, str], str | None] | None = None,
    register_game_id: Callable[[dict, dict, str], Any] | None = None,
) -> dict:
    """Rafraîchit un seul match choisi, sans boucles sur le calendrier.

    Expert : list_games (2 crédits en cache froid) + get_odds/get_game (5).
    Maximum avant match : ajoute get_team_stats pour les deux clubs (10).
    Les appels déjà en cache ne consomment pas de crédit.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    result = {
        "source": "StrikerAPI",
        "automatic": True,
        "external_calls": [],
        "game_id": None,
        "status": "not_configured",
        "message": "Clé StrikerAPI non configurée : aucune requête externe effectuée.",
    }
    if not configured:
        return result

    kickoff = _parse_datetime(match.get("kickoff"))
    if kickoff is None:
        return {**result, "status": "invalid_kickoff", "message": "Coup d'envoi illisible : aucun appel externe."}

    league = league_for_competition(match.get("competition"))
    label = str(match.get("competition") or "").casefold()
    is_english_premier = is_english_premier_competition(match.get("competition"))
    if league is None and not is_english_premier:
        return {
            **result,
            "status": "unsupported_competition",
            "message": "Compétition non couverte par StrikerAPI : MatchIQ conserve ses autres sources.",
        }

    params = {"date": kickoff.date().isoformat(), "limit": 100}
    if league:
        params["league"] = league
    # Store the exact competition context used by the successful lookup.
    source_scope = league or "english_premier_league_default"

    def invoke(tool: str, request_params: dict):
        payload, metadata, cached, captured = call_cached(tool, request_params)
        result["external_calls"].append({
            "tool": tool,
            "cached": bool(cached),
            "captured_at": captured,
            "credits_used": metadata.get("credits_used"),
        })
        return payload

    try:
        # A previously verified identifier avoids repeating list_games. The
        # get_odds response itself must still identify the same fixture.
        odds_payload_prefetched = None
        registered_game_id = None
        if kickoff > now and lookup_game_id is not None:
            registered_game_id = lookup_game_id(match, source_scope)

        if registered_game_id:
            game_id = str(registered_game_id).strip()
            if not game_id:
                return {**result, "status": "invalid_registered_game_id", "message": "L'identifiant StrikerAPI enregistré est vide."}
            result["game_id"] = game_id
            result["identifier_reused"] = True
            odds_payload_prefetched = invoke("get_odds", {"game_id": game_id})
            odds_games = odds_payload_prefetched.get("games") if isinstance(odds_payload_prefetched, dict) else None
            exact_games = [
                game for game in (odds_games or [])
                if isinstance(game, dict) and str(game.get("game_id") or "").strip() == game_id
            ]
            identity_games = [game for game in exact_games if _same_fixture(match, game)]
            if len(exact_games) != 1 or len(identity_games) != 1:
                return {
                    **result,
                    "status": "registered_identifier_mismatch",
                    "message": "L'identifiant StrikerAPI enregistré n'a pas renvoyé une et une seule rencontre dont les équipes et le coup d'envoi correspondent. Aucune cote n'est acceptée.",
                }
            game = identity_games[0]
        else:
            listing = invoke("list_games", params)
            games = listing.get("games") if isinstance(listing, dict) else None
            if not isinstance(games, list):
                return {**result, "status": "invalid_provider_response", "message": "StrikerAPI n'a pas renvoyé de liste de matchs exploitable."}

            candidates = [game for game in games if isinstance(game, dict) and _same_fixture(match, game)]
            if not candidates:
                return {**result, "status": "fixture_not_found", "message": "Match non retrouvé dans la compétition/date StrikerAPI ; aucune donnée n'a été associée par approximation."}
            if len(candidates) != 1:
                return {**result, "status": "ambiguous_fixture", "message": "Plusieurs rencontres correspondent aux équipes et à l'heure ; aucun rapprochement automatique appliqué."}

            game = candidates[0]
            game_id = str(game.get("game_id") or "").strip()
            if not game_id:
                return {**result, "status": "missing_game_id", "message": "La rencontre source n'a pas d'identifiant StrikerAPI."}
            result["game_id"] = game_id

        result["source_game_status"] = game.get("status")
        local_score = _score_pair(match)
        source_score = _source_score_pair(game)
        if local_score is not None and source_score is not None and local_score != source_score:
            return {**result, "status": "score_conflict", "message": "Le score local et le score StrikerAPI diffèrent ; aucune statistique n'est importée."}

        # Persist only a provider-issued ID after strict team/time matching.
        # The identity service writes a source link, not fabricated observations.
        if not registered_game_id and kickoff > now and register_game_id is not None:
            registration = register_game_id(match, game, source_scope)
            result["identifier_registered"] = bool(registration)

        if kickoff > now:
            if str(game.get("status") or "").casefold() in {"final", "completed", "complete"}:
                return {**result, "status": "unexpected_final_status", "message": "StrikerAPI indique déjà un match terminé ; les cotes pré-match ne sont pas récupérées."}
            odds_payload = odds_payload_prefetched
            if odds_payload is None:
                odds_payload = invoke("get_odds", {"game_id": game_id})
            odds_games = odds_payload.get("games") if isinstance(odds_payload, dict) else None
            matched_odds = [
                g for g in (odds_games or [])
                if isinstance(g, dict) and str(g.get("game_id") or "").strip() == game_id
            ]
            identity_checked_odds = [g for g in matched_odds if _same_fixture(match, g)]
            if len(matched_odds) != 1 or len(identity_checked_odds) != 1:
                return {
                    **result,
                    "status": "odds_identity_mismatch",
                    "message": "La réponse get_odds ne contient pas exactement une rencontre correspondant aux équipes et au coup d'envoi sélectionnés. Les cotes ne sont pas acceptées.",
                }
            matched_odds = identity_checked_odds
            book_count = sum(
                len(g.get("books") or [])
                for g in matched_odds
                if isinstance(g.get("books") or [], list)
            )
            status = "odds_fetched" if book_count else "odds_not_found"
            message = (
                f"Cotes bookmaker récupérées pour le match sélectionné ({book_count} ligne(s) bookmaker) ; leur fraîcheur est contrôlée séparément."
                if book_count else
                "Match identifié, mais StrikerAPI n'a pas fourni de ligne bookmaker pour cette rencontre."
            )
            if include_team_stats:
                season = kickoff.year if league in {"mls", "nwsl", "ligamx", "brazil", "argentina"} or kickoff.month >= 7 else kickoff.year - 1
                # team est optionnel dans get_team_stats : une seule réponse
                # fournit les moyennes de toute la ligue pour les deux clubs.
                invoke("get_team_stats", {"season": season, **({"league": league} if league else {})})
            return {**result, "source_game": game, "status": status, "message": message, "team_stats_requested": bool(include_team_stats)}

        source_status = str(game.get("status") or "").casefold()
        if source_status not in {"final", "completed", "complete"}:
            return {**result, "status": "match_not_final", "message": "La source ne confirme pas encore la fin du match ; aucune statistique définitive n'est importée."}
        stats_payload = invoke("get_game", {"game_id": game_id})
        stats_game = stats_payload.get("game") if isinstance(stats_payload, dict) else None
        teams = stats_payload.get("team_stats") if isinstance(stats_payload, dict) else None
        players = stats_payload.get("players") if isinstance(stats_payload, dict) else None
        has_stats = bool((isinstance(teams, list) and teams) or (isinstance(players, list) and players))
        return {
            **result,
            "source_game": game,
            "status": "match_stats_fetched" if has_stats else "match_stats_empty",
            "source_game_status": (stats_game or {}).get("status") if isinstance(stats_game, dict) else source_status,
            "message": "Statistiques de la rencontre terminée récupérées." if has_stats else "Le match est identifié, mais StrikerAPI ne renvoie pas de statistiques détaillées pour cette saison/compétition.",
        }
    except Exception as exc:
        error_metadata = getattr(exc, "metadata", {})
        if not isinstance(error_metadata, dict):
            error_metadata = {}
        status_code = getattr(exc, "status_code", None)
        if status_code is None:
            status_code = error_metadata.get("http_status")
        try:
            status_code = int(status_code) if status_code is not None else None
        except (TypeError, ValueError, OverflowError):
            status_code = None
        message = str(getattr(exc, "detail", exc))[:300]
        if status_code == 429 and "anti-répétition" in message.casefold():
            status = "retry_suppressed"
            retryable = False
        elif status_code == 429 and ("avant réseau" in message.casefold() or "budget dépensable" in message.casefold()):
            status = "budget_blocked"
            retryable = False
        elif status_code == 429:
            status = "provider_rate_limited"
            retryable = True
        elif status_code is not None and 500 <= status_code <= 599:
            status = "provider_server_error_refunded"
            retryable = True
        else:
            status = "provider_error"
            retryable = False
        return {
            **result,
            "status": status,
            "error_http_status": status_code,
            "retryable_after_backoff": retryable,
            "message": message,
        }
