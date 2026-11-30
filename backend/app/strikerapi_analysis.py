from __future__ import annotations

"""Rapprochement local MatchIQ / StrikerAPI.

Aucun appel réseau n'est effectué dans ce module.
Les cotes sont lues exclusivement depuis le cache SQLite local.
"""

import json
import os
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ODDS_MAX_AGE_SECONDS = 6 * 60 * 60
STRIKER_MAX_AGE_SECONDS = 24 * 60 * 60
PLAYER_STATS_MAX_AGE_SECONDS = 7 * 24 * 60 * 60

STRIKER_KEY_PATH = Path.home() / ".config/matchiq/strikerapi_key"
FOOTBALL_KEY_PATH = Path.home() / ".config/matchiq/api_football_key"


def _parse_datetime(value: Any):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _age_seconds(value: Any) -> float | None:
    parsed = _parse_datetime(value)
    if parsed is None:
        return None
    return max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds())


def _key_configured(env_names, file_path) -> bool:
    if any(os.environ.get(name, "").strip() for name in env_names):
        return True
    try:
        return bool(file_path.is_file() and file_path.read_text().strip())
    except OSError:
        return False


def _connect(db_path):
    conn = sqlite3.connect(str(Path(db_path)), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def _normalize_team(value: Any) -> str:
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = value.lower().replace("&", " and ")

    cleaned = "".join(c if c.isalnum() else " " for c in value)
    tokens = [
        token for token in cleaned.split()
        if token not in {
            "fc", "cf", "sc", "afc", "ac", "club",
            "football", "the", "de", "of",
        }
    ]
    key = " ".join(tokens)

    aliases = {
        "man utd": "manchester united",
        "man united": "manchester united",
        "manchester utd": "manchester united",
        "man city": "manchester city",
        "spurs": "tottenham hotspur",
        "tottenham": "tottenham hotspur",
        "nott forest": "nottingham forest",
        "nottingham": "nottingham forest",
        "brighton": "brighton and hove albion",
        "newcastle": "newcastle united",
        "leeds": "leeds united",
        "bournemouth": "bournemouth",
        "ipswich": "ipswich town",
    }
    return aliases.get(key, key)


def _american_to_decimal(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        odd = float(value)
    except (TypeError, ValueError):
        return None

    if odd == 0:
        return None
    if odd > 0:
        decimal = 1.0 + odd / 100.0
    else:
        decimal = 1.0 + 100.0 / abs(odd)

    if decimal <= 1.0 or decimal > 1001.0:
        return None
    return round(decimal, 4)


def _valid_line(game: dict) -> dict | None:
    line = game.get("line")
    if not isinstance(line, dict):
        return None

    american = {
        "home": line.get("home_ml"),
        "draw": line.get("draw_ml"),
        "away": line.get("away_ml"),
    }
    decimal = {
        key: _american_to_decimal(value)
        for key, value in american.items()
    }

    if any(value is None for value in decimal.values()):
        return None

    return {
        "american": american,
        "decimal": decimal,
        "bookmaker_count": line.get("books"),
        "median_total": line.get("total"),
        "median_home_handicap": line.get("home_handicap"),
    }


def lookup_cached_schedule_odds(
    db_path,
    match: dict,
    *,
    max_age_seconds: int = ODDS_MAX_AGE_SECONDS,
) -> dict:
    """Cherche une cote 1N2 sans réseau et sans consommer de crédit."""
    if match.get("home_score") is not None or match.get("away_score") is not None:
        return {
            "status": "not_applicable_completed_match",
            "source": "StrikerAPI",
            "reason": "Une cote pré-match n'est pas appliquée à un match avec score enregistré.",
        }

    home_key = _normalize_team(match.get("home_team"))
    away_key = _normalize_team(match.get("away_team"))
    target_kickoff = _parse_datetime(match.get("kickoff"))

    if not home_key or not away_key or target_kickoff is None:
        return {
            "status": "not_matchable",
            "source": "StrikerAPI",
            "reason": "Noms des équipes ou coup d'envoi insuffisants pour une correspondance sûre.",
        }

    try:
        with _connect(db_path) as conn:
            exists = conn.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='matchiq_strikerapi_cache'
            """).fetchone()

            if not exists:
                return {"status": "not_in_cache", "source": "StrikerAPI"}

            rows = conn.execute("""
                SELECT payload_json, captured_at
                FROM matchiq_strikerapi_cache
                WHERE tool='get_schedule'
                ORDER BY captured_at DESC
                LIMIT 30
            """).fetchall()
    except sqlite3.Error:
        return {"status": "cache_unavailable", "source": "StrikerAPI"}

    stale_candidate = None

    for row in rows:
        captured_at = row["captured_at"]
        age = _age_seconds(captured_at)

        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue

        if not isinstance(payload, dict):
            continue

        games = payload.get("games")
        if not isinstance(games, list):
            continue

        for game in games:
            if not isinstance(game, dict):
                continue

            home = game.get("home") or {}
            away = game.get("away") or {}
            if not isinstance(home, dict) or not isinstance(away, dict):
                continue

            if (
                _normalize_team(home.get("name")) != home_key
                or _normalize_team(away.get("name")) != away_key
            ):
                continue

            kickoff = _parse_datetime(game.get("starts_at"))
            if kickoff is None:
                kickoff = _parse_datetime(game.get("date"))

            if kickoff is None or abs(
                (kickoff - target_kickoff).total_seconds()
            ) > 4 * 60 * 60:
                continue

            candidate = {
                "source": "StrikerAPI",
                "status": "stale",
                "game_id": str(game.get("game_id") or ""),
                "home_team": home.get("name"),
                "away_team": away.get("name"),
                "starts_at": game.get("starts_at"),
                "captured_at": captured_at,
                "age_seconds": age,
            }

            line = _valid_line(game)
            if line is None:
                candidate["reason"] = "Aucune ligne 1N2 complète dans le cache."
                if stale_candidate is None:
                    stale_candidate = candidate
                continue

            if age is None or age > max_age_seconds:
                candidate["reason"] = (
                    "La cote en cache est trop ancienne pour être considérée fraîche."
                )
                candidate["bookmaker_count"] = line["bookmaker_count"]
                if stale_candidate is None:
                    stale_candidate = candidate
                continue

            return {
                **candidate,
                "status": "fresh",
                "market": "1N2",
                "odds_american": line["american"],
                "odds_decimal": line["decimal"],
                "bookmaker_count": line["bookmaker_count"],
                "median_total": line["median_total"],
                "median_home_handicap": line["median_home_handicap"],
                "method": "Médiane agrégée StrikerAPI, non prix individuel par bookmaker.",
            }

    if stale_candidate:
        return stale_candidate

    return {
        "status": "not_in_cache",
        "source": "StrikerAPI",
        "reason": "Aucune rencontre ne correspond aux équipes et à l'heure du match dans le cache.",
    }


def enrich_report_with_cached_odds(report: dict, match: dict, db_path) -> dict:
    """Enrichit un rapport sans effectuer de requête externe."""
    odds = lookup_cached_schedule_odds(db_path, match)
    report["strikerapi_odds"] = odds

    fresh = odds.get("status") == "fresh"
    report["real_odds_available"] = fresh
    report["real_odds_source"] = "StrikerAPI" if fresh else None

    if not fresh:
        if odds.get("status") == "stale":
            age = odds.get("age_seconds")
            age_text = (
                f"{age / 3600:.1f} heure(s)" if isinstance(age, (int, float))
                else "d'âge inconnu"
            )
            report["report_text"] = (
                str(report.get("report_text") or "")
                + "\n\nCOTES STRIKERAPI EN CACHE — NON UTILISÉES\n"
                + f"Une ligne possible existe mais elle date de {age_text}. "
                + "MatchIQ ne la considère pas comme une cote fraîche."
            )
        return report

    decimal = odds["odds_decimal"]
    american = odds["odds_american"]
    books = odds.get("bookmaker_count")
    captured = odds.get("captured_at")
    game_id = odds.get("game_id")

    market_odds = {
        "home_win": decimal["home"],
        "draw": decimal["draw"],
        "away_win": decimal["away"],
    }

    for collection_name in ("markets",):
        values = report.get(collection_name)
        if isinstance(values, list):
            for item in values:
                if not isinstance(item, dict):
                    continue
                key = item.get("market")
                if key in market_odds:
                    item["real_odds"] = market_odds[key]
                    item["real_odds_source"] = "StrikerAPI median 1N2"
                    item["odds_captured_at"] = captured

    auto = report.get("pre_match_analysis")
    if isinstance(auto, dict):
        auto["real_odds_available"] = True
        auto["real_odds_source"] = "StrikerAPI"
        for item in auto.get("markets") or []:
            if not isinstance(item, dict):
                continue
            key = item.get("market")
            if key in market_odds:
                item["real_odds"] = market_odds[key]
                item["real_odds_source"] = "StrikerAPI median 1N2"
                item["odds_captured_at"] = captured

    report["report_text"] = str(report.get("report_text") or "")
    replacements = {
        (
            "Cotes bookmaker : indisponibles. Aucune value bet réelle "
            "ne peut être classée sans cote datée et comparable."
        ): (
            "Une cote 1N2 médiane StrikerAPI est disponible dans la section "
            "ci-dessous. Cela ne suffit pas à confirmer une value bet."
        ),
        (
            "Les cotes réelles restent absentes. Aucune value bet n'est "
            "confirmée par cette estimation."
        ): (
            "Des cotes 1N2 médianes StrikerAPI sont disponibles. "
            "Aucune value bet n'est confirmée par cette estimation."
        ),
        "Aucune cote bookmaker réelle et récente n'est connectée.": (
            "Des cotes 1N2 médianes StrikerAPI sont disponibles pour cette "
            "rencontre ; les prix de chaque bookmaker ne sont pas affichés ici."
        ),
        "Les cotes, compositions, blessures et statistiques de joueurs ne sont pas connectées.": (
            "Les cotes 1N2 médianes StrikerAPI sont disponibles ; les "
            "compositions, blessures et statistiques individuelles restent à vérifier."
        ),
    }

    replacements.update({
        "Les cotes, compositions, blessures et statistiques de joueurs ne sont pas connectées à ce rapport.": (
            "Les cotes 1N2 médianes StrikerAPI sont disponibles lorsqu'une "
            "correspondance fraîche est confirmée. Les compositions, blessures "
            "et statistiques individuelles restent à vérifier."
        ),
        "Modèle non calibré ; aucune cote réelle connectée.": (
            "Modèle non calibré ; des cotes 1N2 médianes StrikerAPI sont "
            "disponibles pour cette rencontre, sans garantie de valeur."
        ),
    })

    for old, new in replacements.items():
        report["report_text"] = report["report_text"].replace(old, new)

    report["report_text"] += (
        "\n\nCOTES 1N2 — STRIKERAPI\n"
        f"Match source : {odds.get('home_team')} — {odds.get('away_team')}\n"
        f"Identifiant de la source : {game_id}\n"
        f"Cotes américaines médianes : domicile {american['home']}, "
        f"nul {american['draw']}, extérieur {american['away']}.\n"
        f"Cotes décimales correspondantes : domicile {decimal['home']:.3f}, "
        f"nul {decimal['draw']:.3f}, extérieur {decimal['away']:.3f}.\n"
        f"Nombre de bookmakers dans l'agrégation : {books if books is not None else 'non communiqué'}.\n"
        f"Capture locale du cache : {captured}.\n"
        "Ces valeurs sont des médianes agrégées, pas les prix propres à "
        "chaque bookmaker. Une cote observée n'est pas une preuve de valeur ; "
        "le modèle MatchIQ reste expérimental et non calibré."
    )

    limitations = report.get("limitations")
    if isinstance(limitations, list):
        limitations = [
            item for item in limitations
            if not any(term in str(item).lower() for term in (
                "aucune cote bookmaker réelle",
                "aucune cote bookmaker",
                "cotes réelles restent absentes",
                "cotes bookmaker connectées",
            ))
        ]
        limitations.append(
            "Cotes 1N2 médianes StrikerAPI : elles ne représentent pas "
            "les prix individuels de chaque bookmaker."
        )
        limitations.append(
            "Probabilités MatchIQ non calibrées : aucune rentabilité ni "
            "value bet n'est confirmée."
        )
        report["limitations"] = limitations

    report["data_quality"] = "partial_with_real_odds"
    return report






def lookup_cached_source_game(db_path, match: dict) -> dict | None:
    """Résout un match exact à partir des réponses list_games/get_schedule déjà en cache."""
    home_key = _normalize_team(match.get("home_team"))
    away_key = _normalize_team(match.get("away_team"))
    target = _parse_datetime(match.get("kickoff"))
    if not home_key or not away_key or target is None:
        return None
    try:
        with _connect(db_path) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='matchiq_strikerapi_cache'"
            ).fetchone()
            if not exists:
                return None
            rows = conn.execute(
                "SELECT payload_json FROM matchiq_strikerapi_cache "
                "WHERE tool IN ('list_games','get_schedule') ORDER BY captured_at DESC LIMIT 200"
            ).fetchall()
    except sqlite3.Error:
        return None
    candidates = []
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue
        for game in (payload.get("games") or []) if isinstance(payload, dict) else []:
            if not isinstance(game, dict):
                continue
            home = game.get("home") or {}
            away = game.get("away") or {}
            if not isinstance(home, dict) or not isinstance(away, dict):
                continue
            if _normalize_team(home.get("name")) != home_key or _normalize_team(away.get("name")) != away_key:
                continue
            kickoff = _parse_datetime(game.get("starts_at") or game.get("date"))
            if kickoff is None or abs((kickoff-target).total_seconds()) > 4*3600:
                continue
            candidates.append(game)
    unique = {str(item.get("game_id")): item for item in candidates if item.get("game_id")}
    return next(iter(unique.values())) if len(unique) == 1 else None

def _resolve_game_id_from_odds_cache(db_path, match: dict) -> str | None:
    """Résout l'identifiant StrikerAPI depuis get_odds si list_games n'est pas en cache."""
    home_key = _normalize_team(match.get("home_team"))
    away_key = _normalize_team(match.get("away_team"))
    target = _parse_datetime(match.get("kickoff"))
    if not home_key or not away_key or target is None:
        return None
    try:
        with _connect(db_path) as conn:
            rows = conn.execute(
                "SELECT payload_json FROM matchiq_strikerapi_cache "
                "WHERE tool='get_odds' ORDER BY captured_at DESC LIMIT 100"
            ).fetchall()
    except sqlite3.Error:
        return None
    candidates = set()
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue
        for game in payload.get("games") or [] if isinstance(payload, dict) else []:
            if not isinstance(game, dict):
                continue
            home, away = game.get("home") or {}, game.get("away") or {}
            if not isinstance(home, dict) or not isinstance(away, dict):
                continue
            if (_normalize_team(home.get("name")) != home_key
                    or _normalize_team(away.get("name")) != away_key):
                continue
            kickoff = _parse_datetime(game.get("starts_at") or game.get("date"))
            if kickoff is None or abs((kickoff-target).total_seconds()) > 4*3600:
                continue
            game_id = str(game.get("game_id") or "").strip()
            if game_id:
                candidates.add(game_id)
    return next(iter(candidates)) if len(candidates) == 1 else None


def lookup_cached_bookmaker_odds(
    db_path, match: dict, game_id: str | None, *, max_age_seconds: int = ODDS_MAX_AGE_SECONDS
) -> dict:
    """Lit les cotes par bookmaker d'un match précis depuis le cache StrikerAPI."""
    empty = {"source": "StrikerAPI", "status": "not_in_cache", "game_id": game_id, "books": []}
    kickoff = _parse_datetime(match.get("kickoff"))
    now = datetime.now(timezone.utc)
    if kickoff is None or kickoff <= now:
        return {**empty, "status": "not_applicable_not_upcoming"}
    if not game_id:
        game_id = _resolve_game_id_from_odds_cache(db_path, match)
        empty["game_id"] = game_id
    if not game_id:
        return {**empty, "status": "game_id_unavailable"}
    try:
        with _connect(db_path) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='matchiq_strikerapi_cache'"
            ).fetchone()
            if not exists:
                return {**empty, "status": "cache_unavailable"}
            rows = conn.execute(
                "SELECT payload_json, captured_at FROM matchiq_strikerapi_cache "
                "WHERE tool='get_odds' ORDER BY captured_at DESC LIMIT 100"
            ).fetchall()
    except sqlite3.Error:
        return {**empty, "status": "cache_unavailable"}

    stale_books = []
    matched_game = False
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        for game in payload.get("games") or []:
            if not isinstance(game, dict) or str(game.get("game_id")) != str(game_id):
                continue
            matched_game = True
            for book in game.get("books") or []:
                if not isinstance(book, dict):
                    continue
                source_type = str(book.get("source") or "").strip().casefold()
                book_captured_at = book.get("captured_at")
                # Pour les flux daily, l'horodatage SQLite date la réponse
                # lorsqu'une ligne n'a pas son propre timestamp. Pour archive
                # et final, ne jamais inventer l'heure de fixation du prix.
                if book_captured_at:
                    captured = book_captured_at
                elif source_type in {"archive", "final"}:
                    captured = None
                else:
                    captured = row["captured_at"]
                parsed = _parse_datetime(captured)
                age = (now - parsed).total_seconds() if parsed else None
                prices = {}
                line_labels = set()
                for side in ("home", "draw", "away"):
                    close_value = book.get(f"{side}_ml_close")
                    open_value = book.get(f"{side}_ml_open")
                    value = close_value if close_value is not None else open_value
                    line_labels.add("closing" if close_value is not None else "opening")
                    decimal = _american_to_decimal(value)
                    if decimal is not None:
                        prices[side] = decimal
                if set(prices) != {"home", "draw", "away"}:
                    continue
                entry = {
                    "bookmaker": str(book.get("provider") or "Bookmaker inconnu")[:80],
                    "source_type": book.get("source"),
                    "captured_at": captured,
                    "age_seconds": age,
                    "line_type": "closing" if line_labels == {"closing"} else "opening" if line_labels == {"opening"} else "mixed",
                    "odds_decimal": prices,
                }
                # Une ligne archive porte l'heure réelle du snapshot : elle
                # peut être fraîche si le snapshot est récent et le match à venir.
                # Une ligne final ne porte que l'heure de dernière récupération,
                # pas nécessairement l'heure du prix : elle reste non fraîche.
                if (age is not None and 0 <= age <= max_age_seconds
                        and source_type != "final"):
                    stale_books.append(entry)
                else:
                    stale_books.append({**entry, "stale": True})
            break
    if not matched_game:
        return {**empty, "status": "not_in_cache"}
    fresh = [book for book in stale_books if not book.get("stale")]
    if fresh:
        return {**empty, "status": "fresh", "books": fresh, "bookmaker_count": len(fresh),
                "captured_at": max((b.get("captured_at") or "") for b in fresh)}
    if stale_books:
        return {**empty, "status": "stale", "books": stale_books, "bookmaker_count": 0}
    return {**empty, "status": "no_book_lines", "reason": "Aucune ligne 1N2 complète par bookmaker dans la réponse StrikerAPI."}


def enrich_report_with_cached_bookmaker_odds(report: dict, match: dict, db_path) -> dict:
    automation = report.get("strikerapi_automation") or {}
    game_id = automation.get("game_id")
    if not game_id:
        cached_game = lookup_cached_source_game(db_path, match)
        game_id = (cached_game or {}).get("game_id")
    odds = lookup_cached_bookmaker_odds(db_path, match, game_id)
    report["strikerapi_bookmaker_odds"] = odds
    if odds.get("status") != "fresh":
        return report

    report["real_odds_available"] = True
    report["real_odds_source"] = "StrikerAPI — cotes par bookmaker"
    report["best_bookmaker_odds"] = {
        side: max(
            ((book["odds_decimal"][side], book["bookmaker"]) for book in odds["books"]),
            default=(None, None),
            key=lambda item: item[0] if item[0] is not None else 0,
        )
        for side in ("home", "draw", "away")
    }
    lines = [
        "",
        "COTES BOOKMAKER — STRIKERAPI",
        f"Match StrikerAPI : {game_id}.",
        f"Bookmakers avec 1N2 complet et capture récente : {len(odds['books'])}.",
    ]
    for book in odds["books"][:20]:
        prices = book["odds_decimal"]
        lines.append(
            f"- {book['bookmaker']} ({book['line_type']}, capture {book.get('captured_at') or 'non datée'}) : "
            f"1 {prices['home']:.3f} | N {prices['draw']:.3f} | 2 {prices['away']:.3f}."
        )
    lines.append(
        "Les lignes sont conservées bookmaker par bookmaker. Leur présence ne prouve pas une value bet ; le modèle MatchIQ reste non calibré."
    )
    report["report_text"] = str(report.get("report_text") or "") + "\n" + "\n".join(lines)
    limitations = report.get("limitations")
    if isinstance(limitations, list):
        limitations = [x for x in limitations if "aucune cote bookmaker réelle" not in str(x).casefold()]
        limitations.append("Cotes 1N2 individuelles StrikerAPI : les bookmakers et horodatages sont affichés ; couverture variable selon le match.")
        limitations.append("Probabilités MatchIQ non calibrées : aucune value bet n'est confirmée par la seule présence de cotes.")
        report["limitations"] = limitations
    return report


def lookup_cached_team_stats(db_path, match: dict, game_info: dict, *, max_age_seconds: int = 7 * 86400) -> dict:
    """Lit une réponse get_team_stats de ligue et isole les deux équipes exactes."""
    empty = {"source": "StrikerAPI", "status": "not_in_cache", "home": None, "away": None}
    if not isinstance(game_info, dict):
        return empty
    home_ref = (game_info.get("home") or {}).get("team_id")
    away_ref = (game_info.get("away") or {}).get("team_id")
    if not home_ref or not away_ref:
        return {**empty, "status": "team_ids_unavailable"}
    try:
        with _connect(db_path) as conn:
            rows = conn.execute(
                "SELECT params_json,payload_json,captured_at FROM matchiq_strikerapi_cache "
                "WHERE tool='get_team_stats' ORDER BY captured_at DESC LIMIT 100"
            ).fetchall()
    except sqlite3.Error:
        return {**empty, "status": "cache_unavailable"}

    now = datetime.now(timezone.utc)
    for row in rows:
        try:
            params = json.loads(row["params_json"])
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue
        captured = _parse_datetime(row["captured_at"])
        age = (now - captured).total_seconds() if captured else None
        if age is None or age < 0 or age > max_age_seconds:
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("teams"), list):
            continue
        teams = payload["teams"]
        # If the request was team-filtered, only trust it for that team.
        requested_team = str(params.get("team") or "")
        wanted = {str(home_ref), str(away_ref)}
        if requested_team and requested_team not in wanted:
            continue
        found = {}
        for team in teams:
            if not isinstance(team, dict):
                continue
            team_id = str(team.get("team_id") or "")
            if team_id in wanted:
                found[team_id] = {"captured_at": row["captured_at"], "data": team, "season": payload.get("season")}
        if str(home_ref) in found and str(away_ref) in found:
            return {**empty, "status": "available", "home": found[str(home_ref)], "away": found[str(away_ref)]}
    return empty


def enrich_report_with_cached_team_stats(report: dict, match: dict, db_path) -> dict:
    automation = report.get("strikerapi_automation") or {}
    game_info = automation.get("source_game") or lookup_cached_source_game(db_path, match)
    stats = lookup_cached_team_stats(db_path, match, game_info)
    report["strikerapi_team_stats"] = stats
    if stats.get("status") != "available":
        return report
    report["advanced_team_statistics_available"] = True
    report["team_season_averages_available"] = True
    labels = (
        ("games", "Matchs échantillonnés"), ("goals_for", "Buts marqués/match"),
        ("goals_against", "Buts encaissés/match"), ("xg_for", "xG pour/match"),
        ("xg_against", "xG contre/match"), ("shots_for", "Tirs pour/match"),
        ("shots_against", "Tirs concédés/match"), ("shots_on_target_for", "Tirs cadrés pour/match"),
        ("possession_pct", "Possession moyenne %"), ("pass_accuracy_pct", "Précision des passes %"),
        ("corners", "Corners/match"), ("clean_sheets", "Clean sheets"),
    )
    report_text = str(report.get("report_text") or "")
    section = ["", "STATISTIQUES SAISONNIÈRES DES ÉQUIPES — STRIKERAPI", "Moyennes publiées par match sur la saison indiquée ; ce ne sont pas des statistiques du match à venir."]
    for side, side_label in (("home", match.get("home_team") or "Domicile"), ("away", match.get("away_team") or "Extérieur")):
        entry = stats[side]
        values = entry["data"]
        metrics = [f"{label} : {values[key]}" for key, label in labels if values.get(key) is not None]
        section.append(f"{side_label} (saison {entry.get('season')}) — " + "; ".join(metrics) + ".")
    report["report_text"] = report_text + "\n" + "\n".join(section)
    report["limitations"] = list(report.get("limitations") or []) + [
        "Les statistiques StrikerAPI get_team_stats sont des moyennes de saison, dépendantes de la couverture et du nombre de matchs ; elles ne prédisent pas les statistiques du prochain match."
    ]
    return report

def lookup_cached_game_stats(db_path, match: dict) -> dict:
    """Lit les statistiques d'un match exact depuis le cache, sans réseau."""
    home_key = _normalize_team(match.get("home_team"))
    away_key = _normalize_team(match.get("away_team"))
    target_kickoff = _parse_datetime(match.get("kickoff"))

    if not home_key or not away_key or target_kickoff is None:
        return {
            "status": "not_matchable",
            "source": "StrikerAPI",
            "reason": "Équipes ou coup d'envoi insuffisants.",
        }

    try:
        with _connect(db_path) as conn:
            table = conn.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='matchiq_strikerapi_cache'
            """).fetchone()

            if not table:
                return {
                    "status": "not_in_cache",
                    "source": "StrikerAPI",
                    "reason": "Cache StrikerAPI absent.",
                }

            rows = conn.execute("""
                SELECT payload_json, captured_at
                FROM matchiq_strikerapi_cache
                WHERE tool='get_game'
                ORDER BY captured_at DESC
                LIMIT 200
            """).fetchall()
    except sqlite3.Error:
        return {
            "status": "cache_unavailable",
            "source": "StrikerAPI",
            "reason": "Lecture SQLite impossible.",
        }

    team_fields = (
        "team_id", "abbrev", "home", "goals", "xg",
        "possession_pct", "shots", "shots_on_target", "blocked_shots",
        "corners", "fouls", "yellow_cards", "red_cards", "offsides",
        "saves", "passes", "accurate_passes", "crosses", "accurate_crosses",
        "long_balls", "accurate_long_balls", "tackles", "effective_tackles",
        "interceptions", "clearances", "penalty_goals", "penalty_attempts",
    )
    player_fields = (
        "player_id", "name", "team_id", "starter", "position", "jersey",
        "minute_on", "minute_off", "goals", "assists", "shots",
        "shots_on_target", "fouls_committed", "fouls_suffered",
        "offsides", "yellow_cards", "red_cards", "own_goals",
        "saves", "goals_conceded", "shots_faced",
    )
    event_fields = (
        "minute", "added_minute", "type", "team_id",
        "player_id", "player", "player2", "outcome", "text",
    )
    odds_fields = (
        "provider", "source", "home_ml_open", "home_ml_close",
        "draw_ml_open", "draw_ml_close", "away_ml_open",
        "away_ml_close", "total_open", "total_close",
        "over_odds", "under_odds",
    )

    def select_fields(value, fields):
        if not isinstance(value, dict):
            return {}
        return {key: value.get(key) for key in fields if key in value}

    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue

        if not isinstance(payload, dict):
            continue

        game = payload.get("game")
        if not isinstance(game, dict):
            continue

        home = game.get("home") or {}
        away = game.get("away") or {}
        if not isinstance(home, dict) or not isinstance(away, dict):
            continue

        # Correspondance stricte : mêmes équipes, même ordre, heure proche.
        if (
            _normalize_team(home.get("name")) != home_key
            or _normalize_team(away.get("name")) != away_key
        ):
            continue

        source_kickoff = (
            _parse_datetime(game.get("starts_at"))
            or _parse_datetime(game.get("date"))
        )
        if source_kickoff is None:
            continue

        if abs((source_kickoff - target_kickoff).total_seconds()) > 4 * 3600:
            continue

        # Si MatchIQ a déjà un score final, il doit être cohérent avec la source.
        score_mismatch = False
        for match_key, game_team in (
            ("home_score", home),
            ("away_score", away),
        ):
            local_score = match.get(match_key)
            source_score = game_team.get("score")
            if local_score is not None and source_score is not None:
                try:
                    if int(local_score) != int(source_score):
                        score_mismatch = True
                except (TypeError, ValueError):
                    score_mismatch = True
        if score_mismatch:
            continue

        raw_team_stats = payload.get("team_stats") or []
        raw_players = payload.get("players") or []
        raw_events = payload.get("key_events") or []
        raw_odds = payload.get("odds") or []

        safe_game = {
            "game_id": str(game.get("game_id") or ""),
            "season": game.get("season"),
            "date": game.get("date"),
            "starts_at": game.get("starts_at"),
            "status": game.get("status"),
            "status_detail": game.get("status_detail"),
            "competition": game.get("competition"),
            "venue": game.get("venue"),
            "city": game.get("city"),
            "home": select_fields(
                home, ("team_id", "abbrev", "name", "score")
            ),
            "away": select_fields(
                away, ("team_id", "abbrev", "name", "score")
            ),
        }

        team_stats = [
            select_fields(item, team_fields)
            for item in raw_team_stats
            if isinstance(item, dict)
        ]
        players = [
            select_fields(item, player_fields)
            for item in raw_players
            if isinstance(item, dict)
        ]
        events = [
            {
                **select_fields(item, event_fields),
                "text": str(item.get("text") or "")[:500],
            }
            for item in raw_events[:20]
            if isinstance(item, dict)
        ]
        odds = [
            select_fields(item, odds_fields)
            for item in raw_odds[:12]
            if isinstance(item, dict)
        ]

        if not team_stats and not players:
            continue

        return {
            "status": "available",
            "source": "StrikerAPI",
            "scope": "exact_match_historical_or_completed",
            "captured_at": row["captured_at"],
            "game": safe_game,
            "team_stats": team_stats,
            "players": players,
            "key_events": events,
            "historical_odds": odds,
            "player_count": len(players),
        }

    return {
        "status": "not_in_cache",
        "source": "StrikerAPI",
        "reason": (
            "Aucune statistique de match ne correspond aux deux équipes "
            "et au coup d'envoi de cette rencontre."
        ),
    }


def enrich_report_with_cached_game_stats(
    report: dict, match: dict, db_path
) -> dict:
    """Ajoute des statistiques de match exactes au rapport, sans réseau."""
    stats = lookup_cached_game_stats(db_path, match)
    report["strikerapi_match_stats"] = stats

    if stats.get("status") != "available":
        report["player_statistics_available"] = False
        report["historical_match_statistics_available"] = False
        return report

    game = stats["game"]
    home = game["home"]
    away = game["away"]
    home_name = home.get("name") or "Domicile"
    away_name = away.get("name") or "Extérieur"

    report["player_statistics_available"] = bool(stats["players"])
    report["historical_match_statistics_available"] = True
    report["statistics_available"] = bool(stats["team_stats"])
    report["advanced_team_statistics_available"] = any(
        item.get("xg") is not None
        or item.get("possession_pct") is not None
        for item in stats["team_stats"]
    )

    text = str(report.get("report_text") or "")
    text = text.replace(
        "Indisponible : aucun effectif, temps de jeu, xG/xA individuel, "
        "blessure ou suspension vérifiée n'est connecté. MatchIQ ne les invente.",
        (
            "Des statistiques individuelles observées sont disponibles pour "
            "cette rencontre précise via StrikerAPI. Elles ne vérifient pas "
            "les blessures, suspensions ni les disponibilités actuelles."
        ),
    )
    text = text.replace(
        "Les statistiques individuelles, compositions, blessures et suspensions vérifiées ne sont pas connectées.",
        (
            "Des statistiques individuelles sont disponibles pour cette "
            "rencontre uniquement ; les compositions futures, blessures et "
            "suspensions restent à vérifier."
        ),
    )

    section = [
        "",
        "STATISTIQUES OBSERVÉES DU MATCH — STRIKERAPI",
        f"Match source : {home_name} — {away_name}.",
        f"Compétition : {game.get('competition') or 'Non renseignée'}.",
        f"Date source : {game.get('starts_at') or game.get('date') or 'Non renseignée'}.",
        f"Statut source : {game.get('status_detail') or game.get('status') or 'Non renseigné'}.",
        (
            "Important : ces statistiques appartiennent à cette rencontre "
            "précise. Si elle est passée, elles ne décrivent pas la forme "
            "actuelle des équipes ni la disponibilité des joueurs pour un "
            "autre match."
        ),
        f"Identifiant StrikerAPI : {game.get('game_id')}.",
        f"Capture du cache MatchIQ : {stats.get('captured_at')}.",
    ]

    if home.get("score") is not None and away.get("score") is not None:
        section.append(
            f"Score source : {home.get('score')}–{away.get('score')}."
        )

    labels = {
        "xg": "xG",
        "possession_pct": "Possession %",
        "shots": "Tirs",
        "shots_on_target": "Tirs cadrés",
        "corners": "Corners",
        "fouls": "Fautes",
        "passes": "Passes",
        "accurate_passes": "Passes réussies",
        "yellow_cards": "Cartons jaunes",
        "red_cards": "Cartons rouges",
        "tackles": "Tacles",
        "interceptions": "Interceptions",
    }

    for team_stat in stats["team_stats"]:
        is_home = team_stat.get("home")
        team_name = (
            home_name if is_home is True
            else away_name if is_home is False
            else str(team_stat.get("abbrev") or "Équipe")
        )
        values = []
        for key, label in labels.items():
            value = team_stat.get(key)
            if value is not None:
                values.append(f"{label} : {value}")
        if values:
            section.append(f"{team_name} — " + "; ".join(values) + ".")

    players = stats["players"]
    def player_score(player):
        def number(key):
            try:
                return float(player.get(key) or 0)
            except (TypeError, ValueError):
                return 0.0
        return (
            number("goals") * 10
            + number("assists") * 6
            + number("shots_on_target") * 3
            + number("shots")
            + number("starter")
        )

    selected_players = sorted(players, key=player_score, reverse=True)[:24]
    if selected_players:
        section.extend(["", "STATISTIQUES INDIVIDUELLES OBSERVÉES :"])
        for player in selected_players:
            name = player.get("name") or "Joueur non nommé"
            values = []
            for key, label in (
                ("position", "poste"),
                ("starter", "titulaire"),
                ("goals", "buts"),
                ("assists", "passes décisives"),
                ("shots", "tirs"),
                ("shots_on_target", "tirs cadrés"),
                ("fouls_committed", "fautes commises"),
                ("yellow_cards", "cartons jaunes"),
                ("red_cards", "cartons rouges"),
                ("saves", "arrêts"),
            ):
                value = player.get(key)
                if value is not None:
                    values.append(f"{label} : {value}")
            section.append(
                f"- {name} : " + "; ".join(values) + "."
            )

    if stats["key_events"]:
        section.extend(["", "ÉVÉNEMENTS CLÉS OBSERVÉS :"])
        for event in stats["key_events"][:12]:
            minute = event.get("minute")
            added = event.get("added_minute")
            time_label = f"{minute}'" if minute is not None else "Minute inconnue"
            if added:
                time_label = f"{minute}+{added}'"
            description = event.get("text") or event.get("type") or "Événement"
            section.append(f"- {time_label} {description}")

    text += "\n\n" + "\n".join(section)
    report["report_text"] = text
    report["data_quality"] = "partial_with_cached_historical_match_stats"

    limitations = report.get("limitations")
    if isinstance(limitations, list):
        limitations = [
            item for item in limitations
            if not (
                "statistiques individuelles" in str(item).lower()
                and "composition" not in str(item).lower()
                and "blessure" not in str(item).lower()
            )
        ]
        limitations.append(
            "Les statistiques StrikerAPI concernent uniquement le match "
            "historique correspondant et ne doivent pas être extrapolées."
        )
        limitations.append(
            "Les blessures, suspensions et compositions actuelles ne sont "
            "pas déduites des statistiques d'une rencontre passée."
        )
        report["limitations"] = limitations

    return report


def cached_source_status(db_path) -> dict:
    """État des fournisseurs calculé depuis les caches locaux, sans réseau.

    connected signifie ici qu'une donnée exploitable et suffisamment récente
    est présente dans le cache. Les archives historiques restent distinctes.
    """
    import math
    from backend.app.strikerapi_automation import AUTOMATIC_ENRICHMENT_ENABLED

    now = datetime.now(timezone.utc)

    striker_configured = _key_configured(
        ("STRIKERAPI_API_KEY", "STRIKERAPI_KEY", "STRIKER_API_KEY"), STRIKER_KEY_PATH
    )
    football_configured = _key_configured(
        ("API_FOOTBALL_KEY", "APISPORTS_API_KEY"), FOOTBALL_KEY_PATH
    )

    def cache_age(value):
        captured = _parse_datetime(value)
        if captured is None:
            return None
        seconds = (now - captured).total_seconds()
        # Un horodatage futur n'est jamais considéré comme frais.
        return seconds if seconds >= 0 else None

    def has_numeric_metric(value):
        metric_keys = {
            "appearances", "games_played", "matches_played",
            "minutes", "minutes_played", "goals", "assists",
            "shots", "shots_on_target", "xg", "xa", "rating",
            "saves", "tackles", "effective_tackles", "interceptions",
            "passes", "accurate_passes", "crosses",
            "accurate_crosses", "yellow_cards", "red_cards",
            "fouls_committed", "fouls_suffered", "offsides",
            "goals_conceded", "shots_faced", "clearances",
        }

        if isinstance(value, dict):
            for key, child in value.items():
                normalized = str(key).casefold().replace("-", "_").replace(" ", "_")
                if normalized in metric_keys:
                    if isinstance(child, (int, float)) and not isinstance(child, bool):
                        if math.isfinite(float(child)):
                            return True
                    elif isinstance(child, str):
                        try:
                            number = float(child)
                            if math.isfinite(number):
                                return True
                        except (ValueError, OverflowError):
                            pass
                if has_numeric_metric(child):
                    return True

        elif isinstance(value, (list, tuple)):
            return any(has_numeric_metric(item) for item in value)

        return False

    striker_connected = False
    striker_cache_present = False
    latest_striker_success = None
    cached_entries = 0

    fresh_striker_odds = False
    cached_striker_odds = False
    fresh_api_football_odds = False
    cached_api_football_odds = False

    player_stats_connected = False
    player_stats_cached = False
    stale_player_stats = False
    latest_player_stats_at = None

    cached_match_stats = False
    latest_match_stats_at = None
    match_stats_entries = 0

    def complete_1x2(odds):
        if not isinstance(odds, dict):
            return False

        accepted_markets = {"match winner", "1x2", "match result"}

        for side in ("home", "draw", "away"):
            item = odds.get(side)

            if isinstance(item, dict):
                raw_odd = item.get("odd")
                market = str(item.get("market") or "Match Winner").strip().casefold()
                if market not in accepted_markets:
                    return False
            else:
                raw_odd = item

            try:
                odd = float(raw_odd)
            except (TypeError, ValueError, OverflowError):
                return False

            if not math.isfinite(odd) or odd <= 1:
                return False

        return True

    try:
        with _connect(db_path) as conn:
            striker_table = conn.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='matchiq_strikerapi_cache'
            """).fetchone()

            if striker_table:
                rows = conn.execute("""
                    SELECT tool, payload_json, captured_at
                    FROM matchiq_strikerapi_cache
                    ORDER BY captured_at DESC LIMIT 200
                """).fetchall()

                cached_entries = len(rows)

                for row in rows:
                    tool = row["tool"]
                    captured_at = row["captured_at"]
                    age = cache_age(captured_at)

                    try:
                        payload = json.loads(row["payload_json"])
                    except (TypeError, ValueError):
                        continue

                    if not isinstance(payload, (dict, list)) or not payload:
                        continue

                    # Une réponse non vide indique une utilisation antérieure.
                    # La connexion reste réservée à une capture suffisamment récente.
                    striker_cache_present = True
                    if latest_striker_success is None:
                        latest_striker_success = captured_at

                    if age is not None and age <= STRIKER_MAX_AGE_SECONDS:
                        striker_connected = True

                    if tool == "get_schedule" and isinstance(payload, dict):
                        for game in payload.get("games") or []:
                            if not isinstance(game, dict):
                                continue
                            line = _valid_line(game)
                            if line is None:
                                continue

                            cached_striker_odds = True
                            if age is not None and age <= ODDS_MAX_AGE_SECONDS:
                                fresh_striker_odds = True

                    if tool == "get_odds" and isinstance(payload, dict):
                        for game in payload.get("games") or []:
                            if not isinstance(game, dict):
                                continue
                            if str(game.get("status") or "").casefold() in {"final", "completed", "complete"}:
                                continue
                            if _parse_datetime(game.get("starts_at")) is None or _parse_datetime(game.get("starts_at")) <= now:
                                continue
                            for book in game.get("books") or []:
                                if not isinstance(book, dict):
                                    continue
                                source_type = str(book.get("source") or "").strip().casefold()
                                book_captured_at = book.get("captured_at")
                                # L'heure de réponse sert de fallback pour le flux
                                # daily, jamais pour archive/final sans timestamp propre.
                                if book_captured_at:
                                    captured = cache_age(book_captured_at)
                                elif source_type in {"archive", "final"}:
                                    captured = None
                                else:
                                    captured = cache_age(captured_at)
                                has_all_sides = all(
                                    _american_to_decimal(
                                        book.get(f"{side}_ml_close")
                                        if book.get(f"{side}_ml_close") is not None
                                        else book.get(f"{side}_ml_open")
                                    ) is not None
                                    for side in ("home", "draw", "away")
                                )
                                if has_all_sides:
                                    cached_striker_odds = True
                                    if (captured is not None and captured <= ODDS_MAX_AGE_SECONDS
                                            and source_type != "final"):
                                        fresh_striker_odds = True

                    # Les statistiques d'équipe d'un match exact constituent
                    # une archive historique, pas une couverture de matchs futurs.
                    if (
                        tool == "get_game"
                        and isinstance(payload, dict)
                        and isinstance(payload.get("team_stats"), list)
                        and any(isinstance(x, dict) and x for x in payload["team_stats"])
                    ):
                        cached_match_stats = True
                        match_stats_entries += 1
                        if latest_match_stats_at is None:
                            latest_match_stats_at = captured_at

                    # Contrôle des statistiques individuelles : une simple
                    # fiche de joueur ou une réponse non vide ne suffit plus.
                    player_payload = None

                    if tool in {"get_player", "get_player_games", "get_leaders"}:
                        player_payload = payload

                    elif tool in {"get_game", "get_lineups"}:
                        if isinstance(payload, dict):
                            player_payload = {
                                key: payload.get(key)
                                for key in (
                                    "players", "player_stats", "player_statistics",
                                    "player_lines", "box_scores", "boxscore",
                                )
                                if payload.get(key) is not None
                            }

                    if player_payload is not None and has_numeric_metric(player_payload):
                        player_stats_cached = True
                        if latest_player_stats_at is None:
                            latest_player_stats_at = captured_at

                        if age is not None and age <= PLAYER_STATS_MAX_AGE_SECONDS:
                            player_stats_connected = True
                        else:
                            stale_player_stats = True

            odds_table = conn.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='matchiq_odds_cache'
            """).fetchone()

            if odds_table:
                odds_rows = conn.execute("""
                    SELECT odds_json, captured_at, status
                    FROM matchiq_odds_cache
                    ORDER BY captured_at DESC LIMIT 100
                """).fetchall()

                for row in odds_rows:
                    if str(row["status"] or "ok").casefold() != "ok":
                        continue

                    try:
                        odds = json.loads(row["odds_json"] or "{}")
                    except (TypeError, ValueError):
                        continue

                    if not complete_1x2(odds):
                        continue

                    cached_api_football_odds = True
                    age = cache_age(row["captured_at"])

                    if age is not None and age <= ODDS_MAX_AGE_SECONDS:
                        fresh_api_football_odds = True

    except sqlite3.Error:
        # En cas d'erreur de lecture, ne jamais déclarer une couverture disponible.
        fresh_api_football_odds = False
        fresh_striker_odds = False
        player_stats_connected = False

    odds_connected = fresh_striker_odds or fresh_api_football_odds
    odds_cached = cached_striker_odds or cached_api_football_odds
    odds_configured = striker_configured or football_configured

    if odds_connected:
        odds_status = "ready"
        odds_note = (
            "Au moins une ligne 1N2 complète et récente existe dans un cache local. "
            "La disponibilité reste dépendante du match et du marché."
        )
    elif odds_cached:
        odds_status = "stale_cache"
        odds_note = (
            "Des lignes 1N2 complètes existent en cache, mais aucune n'est "
            "suffisamment récente pour être considérée comme fraîche."
        )
    elif odds_configured:
        odds_status = "configured_not_verified"
        odds_note = (
            "Une clé fournisseur existe, mais aucun cache 1N2 complet et récent "
            "n'a été trouvé."
        )
    else:
        odds_status = "not_configured"
        odds_note = "Aucun fournisseur de cotes n'est configuré."

    if player_stats_connected:
        stats_status = "ready_from_cache"
        stats_note = (
            "Des statistiques individuelles structurées existent dans le cache "
            "et leur capture respecte la durée de fraîcheur configurée."
        )
    elif player_stats_cached or stale_player_stats:
        stats_status = "stale_cache"
        stats_note = (
            "Des statistiques individuelles existent en archive, mais aucune "
            "capture suffisamment récente n'a été confirmée."
        )
    elif striker_configured:
        stats_status = "configured_not_yet_imported"
        stats_note = (
            "La clé StrikerAPI existe, mais aucune statistique individuelle "
            "structurée exploitable n'a été trouvée dans le cache."
        )
    else:
        stats_status = "not_configured"
        stats_note = "Aucun fournisseur de statistiques joueurs n'est configuré."

    return {
        "odds": {
            "configured": odds_configured,
            "connected": odds_connected,
            "status": odds_status,
            "coverage": "Cotes 1N2 complètes et récentes dans les caches StrikerAPI ou API-Football",
            "fresh": odds_connected,
            "cache_present": odds_cached,
            "strikerapi_fresh": fresh_striker_odds,
            "api_football_fresh": fresh_api_football_odds,
            "note": odds_note,
        },
        "player_stats": {
            "configured": striker_configured,
            "connected": player_stats_connected,
            "status": stats_status,
            "coverage": "Statistiques individuelles structurées, présentes en cache et récentes",
            "fresh": player_stats_connected,
            "cache_present": player_stats_cached,
            "last_captured_at": latest_player_stats_at,
            "note": stats_note,
        },
        "match_stats": {
            "configured": striker_configured,
            "connected": cached_match_stats,
            "status": "ready_from_historical_cache" if cached_match_stats else (
                "no_match_statistics_in_cache"
            ),
            "coverage": "Statistiques détaillées uniquement pour les matchs exacts présents en cache",
            "cache_present": cached_match_stats,
            "scope": "exact_match_historical",
            "cache_entries": match_stats_entries,
            "last_captured_at": latest_match_stats_at,
            "note": (
                "Il s'agit d'archives de matchs exacts. Leur présence ne garantit "
                "pas de statistiques actuelles pour une prochaine rencontre."
            ),
        },
        "strikerapi": {
            "configured": striker_configured,
            "connected": striker_connected,
            "status": "ready" if striker_connected else (
                "stale_cache" if striker_cache_present else (
                    "configured_not_yet_used" if striker_configured else "not_configured"
                )
            ),
            "cache_present": striker_cache_present,
            "cached_entries": cached_entries,
            "last_success_at": latest_striker_success,
            "automatic_calls": bool(striker_configured and AUTOMATIC_ENRICHMENT_ENABLED),
            "automatic_enrichment_enabled": bool(AUTOMATIC_ENRICHMENT_ENABLED),
            "automatic_mode": "on_report_match_analysis_and_chat_request",
            "note": (
                "Enrichissement automatique disponible lors d'un rapport, d'une analyse "
                "ou d'une discussion qui construit un rapport, uniquement pour les matchs "
                "éligibles. Cache, budget, réserve et anti-répétition obligatoires. "
                "Saisie manuelle Winamax indépendante."
            ),
        },
    }
