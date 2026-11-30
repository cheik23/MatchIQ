from __future__ import annotations
"""Non-destructive match deduplication and European pre-match shortlist helpers."""
import re
import unicodedata
from bisect import bisect_right
from datetime import date, datetime, time, timedelta, timezone
from difflib import SequenceMatcher

EUROPE_COUNTRIES = (
    "angleterre", "england", "allemagne", "germany", "espagne", "spain", "italie", "italy",
    "france", "pays-bas", "netherlands", "portugal", "ecosse", "scotland", "belgique", "belgium",
    "turquie", "turkey", "suede", "sweden", "norvege", "norway", "danemark", "denmark",
    "autriche", "austria", "suisse", "switzerland", "pologne", "poland", "tchequie", "czech-republic",
    "grece", "greece", "roumanie", "romania", "serbie", "serbia", "croatie", "croatia", "ukraine",
    "irlande", "ireland", "irlande-du-nord", "northern-ireland", "finlande", "finland", "islande", "iceland",
    "hongrie", "hungary", "slovaquie", "slovakia", "slovenie", "slovenia", "bulgarie", "bulgaria",
    "bosnia", "bosnie", "chypre", "cyprus", "malte", "malta", "albanie", "albania", "macedoine",
    "montenegro", "gibraltar", "luxembourg", "estonie", "estonia", "lettonie", "latvia", "lituanie",
    "lithuania", "kosovo", "moldova", "faroes", "liechtenstein", "wales", "pays de galles",
)
EUROPEAN_COMPETITIONS = (
    "champions league", "uefa", "europa league", "conference league", "european championship",
    "european championships", "nations league", "euro qualification", "world cup qualification - europe",
    "uefa youth league", "coupe du roi", "copa del rey", "fa cup", "efl cup", "dfb-pokal",
    "dfb pokal", "coppa italia", "knvb beker", "taça de portugal", "taca de portugal",
)
NON_EUROPE_HINTS = (
    "amerique du nord", "north america", "amerique du sud", "south america", "asie ·", "asia ·",
    "afrique ·", "africa ·", "oceanie ·", "oceania ·", "arabie saoudite", "saudi arabia", "bresil ·", "brazil ·",
    "argentine ·", "argentina ·", "japon ·", "japan ·", "etats-unis", "united states",
    "afc champions league", "agcff", "caf champions league",
    "concacaf", "conmebol",
    "algeria ·", "algerie ·", "tunisia ·", "tunisie ·",
    "guatemala ·", "burkina faso ·", "congo dr ·",
    "ivory coast ·", "cote d ivoire ·",
)
NON_SENIOR_HINTS = ("women", "frauen", "feminin", "féminin", "femenil", "femenino", "feminino", "u19", "u-19", "u18", "u-18", "u21", "u-21", "u23", "u-23", "youth", "junior", "reserve", "reservas", "primavera", "regionaliga", "regionalliga", "oberliga", "spendenliga")

ALIASES = {
    "man utd": "manchester united", "man united": "manchester united", "manchester utd": "manchester united",
    "man city": "manchester city", "ath madrid": "atletico madrid", "atletico de madrid": "atletico madrid",
    "internazionale": "inter milan", "inter": "inter milan", "paris saint germain": "psg", "paris sg": "psg",
    "bayern munich": "bayern munich", "bayern munchen": "bayern munich", "sporting lisbon": "sporting cp",
    "spurs": "tottenham", "olympique lyonnais": "lyon", "ol": "lyon", "olympique de marseille": "marseille",
    "om": "marseille", "as saint etienne": "saint etienne", "st etienne": "saint etienne", "asse": "saint etienne", "saint etienne": "saint etienne",
    "stade brestois 29": "brest", "clermont foot 63": "clermont", "ogc nice": "nice", "rc lens": "lens",
    "as monaco": "monaco", "stade rennais": "rennes", "stade de reims": "reims", "aj auxerre": "auxerre",
    "ac ajaccio": "ajaccio", "paris saint germain fc": "psg", "racing club de strasbourg alsace": "strasbourg",
}

from .match_identity import FIXTURE_SOURCE_PRIORITY as SOURCE_PRIORITY


def _plain(value: object) -> str:
    value = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(c for c in value if not unicodedata.combining(c)).lower().strip()


def normalize_team(value: object) -> str:
    from .match_identity import normalize_team as shared_normalize_team
    return shared_normalize_team(value)



def parse_datetime(value: object) -> datetime | None:
    from .match_identity import parse_datetime as shared_parse_datetime
    return shared_parse_datetime(value)



def competition_family(value: object) -> str:
    from .match_identity import competition_family as shared_competition_family
    return shared_competition_family(value)



def is_european_competition(value: object) -> bool:
    s = _plain(value)
    if not s:
        return False
    if any(hint in s for hint in NON_EUROPE_HINTS):
        return False
    if any(name in s for name in EUROPEAN_COMPETITIONS):
        return True
    if s.startswith("europe ·") or s.startswith("europe:") or s.startswith("europe /"):
        return True
    return any(token in s for token in EUROPE_COUNTRIES)


def is_senior_competition(value: object) -> bool:
    """Écarte les compétitions de jeunes et de réserve."""
    s = _plain(value)
    excluded_hints = (*NON_SENIOR_HINTS, "premier league cup")
    return not any(token in s for token in excluded_hints)



def _match_identity(row: dict) -> tuple[str, str, str] | None:
    from .match_identity import match_identity
    return match_identity(row)



def same_fixture(left: dict, right: dict, *, max_hours: float = 8.0) -> bool:
    from .match_identity import same_fixture as shared_same_fixture
    return shared_same_fixture(left, right, max_hours=max_hours)



def same_historical_match(left: dict, right: dict) -> bool:
    from .match_identity import same_historical_match as shared_same_historical_match
    return shared_same_historical_match(left, right)



def dedupe_upcoming_matches(rows: list[dict]) -> tuple[list[dict], int]:
    from .match_identity import dedupe_upcoming_matches as shared_dedupe
    return shared_dedupe(rows)



def dedupe_historical_rows(rows: list[dict]) -> tuple[list[dict], int]:
    # Drop only same competition family, canonical home/away, date and final score.
    # Conflicting scores are retained and surfaced through normal data-quality limits.
    ordered = sorted(rows, key=lambda r: -SOURCE_PRIORITY.get(str(r.get("data_source") or ""), 0))
    keys: set[tuple] = set()
    kept: list[dict] = []
    duplicates = 0
    for row in ordered:
        dt = parse_datetime(row.get("kickoff"))
        home, away = normalize_team(row.get("home_team")), normalize_team(row.get("away_team"))
        hs, aws = row.get("home_score"), row.get("away_score")
        if dt and home and away and hs is not None and aws is not None:
            key = (competition_family(row.get("competition")), dt.date().isoformat(), home, away, int(hs), int(aws))
            if key in keys:
                duplicates += 1
                continue
            keys.add(key)
        kept.append(row)
    return kept, duplicates


def _asof_key(value: object) -> float | None:
    """Clé monotone d'antériorité certaine, identique à la règle stricte.

    Un horodatage précis n'est utilisable que s'il est strictement antérieur
    à la cible : on décale d'une microseconde pour qu'un simple `<=` sur la
    clé reproduise la comparaison stricte. Une date seule (sans heure) ne
    prouve l'antériorité que si son jour est antérieur : la clé est alors le
    lendemain à minuit UTC.
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            day = date.fromisoformat(raw)
        except ValueError:
            return None
        return datetime.combine(day + timedelta(days=1), time.min, tzinfo=timezone.utc).timestamp()
    parsed = parse_datetime(raw)
    return None if parsed is None else parsed.timestamp() + 1e-6


def build_historical_timeline(rows: list[dict]) -> dict[str, tuple[list[dict], list[float], list[int]]]:
    """Indexe l'historique par famille, avec la règle as-of pré-calculée.

    Le filtre `_historical_row_precedes_target` était appliqué en reparcourant
    toute la famille pour chaque rencontre cible (et en reparsant chaque date),
    ce qui dominait le coût du premier calcul des recommandations. Ici chaque
    ligne n'est analysée qu'une fois ; la sélection se fait par dichotomie et
    l'ordre d'origine (kickoff décroissant) est conservé à l'identique.
    """
    families: dict[str, list[dict]] = {}
    for row in rows:
        family = competition_family(row.get("competition"))
        if not family:
            continue
        families.setdefault(family, []).append(row)
    timeline: dict[str, tuple[list[dict], list[float], list[int]]] = {}
    for family, items in families.items():
        pairs = []
        for position, item in enumerate(items):
            key = _asof_key(item.get("kickoff"))
            if key is not None:
                pairs.append((key, position))
        pairs.sort(key=lambda pair: pair[0])
        timeline[family] = (
            items,
            [key for key, _position in pairs],
            [position for _key, position in pairs],
        )
    return timeline


def history_before(
    timeline: dict[str, tuple[list[dict], list[float], list[int]]],
    family: str,
    target_kickoff: object,
) -> list[dict]:
    """Résultats historiques strictement antérieurs, dans l'ordre d'origine."""
    entry = timeline.get(family)
    if entry is None:
        return []
    items, keys, positions = entry
    target = parse_datetime(target_kickoff)
    if target is None:
        return []
    limit = bisect_right(keys, target.timestamp())
    if limit == 0:
        return []
    return [items[position] for position in sorted(positions[:limit])]


def has_validated_calibration(prediction: dict) -> bool:
    """Fail-closed check for independently validated chronological calibration."""
    if not isinstance(prediction, dict):
        return False
    model = prediction.get("model")
    if not isinstance(model, dict):
        return False
    calibration = prediction.get("calibration") or model.get("calibration")
    if not isinstance(calibration, dict):
        return False
    try:
        sample_size = int(calibration.get("evaluation_sample_size") or 0)
    except (TypeError, ValueError, OverflowError):
        return False
    return bool(
        prediction.get("model_calibrated") is True
        and model.get("calibrated") is True
        and calibration.get("status") == "validated"
        and calibration.get("out_of_sample") is True
        and calibration.get("trained_before_evaluation") is True
        and calibration.get("evaluation_method") in {
            "chronological_out_of_sample",
            "walk_forward_out_of_sample",
        }
        and sample_size >= 500
        and calibration.get("log_loss_improved") is True
        and calibration.get("brier_improved") is True
    )


def sort_odds_refresh_candidates(candidates: list[dict]) -> list[dict]:
    """Prioritize the same competitions used by MatchIQ's odds-analysis views.

    Lower values from odds_competition_priority are preferred, matching the
    ordering already used by /api/analysis/matches. Kickoff and identifiers are
    deterministic tie-breakers. This function performs no I/O.
    """
    from datetime import datetime, timezone

    end_of_time = datetime.max.replace(tzinfo=timezone.utc)
    return sorted(
        candidates,
        key=lambda row: (
            odds_competition_priority(row.get("competition")),
            parse_datetime(row.get("kickoff")) or end_of_time,
            str(row.get("competition") or "").casefold(),
            str(row.get("id") or ""),
        ),
    )


def evaluate_prediction(match: dict, prediction: dict, odds_entry: dict | None) -> dict:
    """Evaluate 1X2 prices without presenting uncalibrated EV as a recommendation."""
    import math

    probs = prediction.get("market_probabilities") or {}
    outcomes = (
        ("home_win", "home", match.get("home_team")),
        ("draw", "draw", "Match nul"),
        ("away_win", "away", match.get("away_team")),
    )
    valid = []
    for key, side, label in outcomes:
        if key not in probs or probs[key] is None:
            continue
        try:
            probability = float(probs[key])
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(probability) and 0.0 <= probability <= 1.0:
            valid.append((key, side, label, probability))
    if not valid:
        raise ValueError("Le moteur n'a renvoyé aucune probabilité 1X2 valide.")

    best_key, best_side, best_label, best_prob = max(valid, key=lambda x: x[3])
    model = prediction.get("model") if isinstance(prediction.get("model"), dict) else {}
    history_n = int(prediction.get("historical_results_used") or model.get("historical_results_used") or 0)
    calibrated = has_validated_calibration(prediction)
    base = {
        "match_id": match.get("id"),
        "competition": match.get("competition"),
        "kickoff": match.get("kickoff"),
        "home_team": match.get("home_team"),
        "away_team": match.get("away_team"),
        "market": best_key,
        "selection": best_label,
        "probability": round(best_prob, 6),
        "probability_percent": round(best_prob * 100, 2),
        "fair_odds_no_margin": round(1.0 / best_prob, 3) if best_prob > 0 else None,
        "historical_results_used": history_n,
        "home_team_form": prediction.get("home_team_form"),
        "away_team_form": prediction.get("away_team_form"),
        "model": model,
        "model_calibrated": calibrated,
        "calibration_status": "validated_chronological_oos" if calibrated else "not_validated",
        "real_odds_available": False,
        "odds_source": None,
        "odds_captured_at": None,
        "odds_1x2": None,
        "odds_status": "unavailable",
        "status": "prediction_without_odds",
        "value_bet_permitted": False,
        "expected_return_percent": None,
        "edge_percent": None,
        "exploratory_expected_return_percent": None,
        "exploratory_edge_percent": None,
        "exploratory_candidate": None,
        "ranking_score": round(best_prob * min(1.0, history_n / 40.0), 6),
        "warning": (
            "Probabilité exploratoire. Une value bet est bloquée tant que "
            "la calibration chronologique hors échantillon n'est pas validée."
        ),
    }
    if not isinstance(odds_entry, dict):
        return base
    if odds_entry.get("status", "ok") != "ok":
        base["odds_status"] = odds_entry.get("status") or "unknown"
        return base

    captured = odds_entry.get("captured_at")
    captured_dt = parse_datetime(captured)
    kickoff_dt = parse_datetime(match.get("kickoff"))
    now = datetime.now(timezone.utc)
    if (
        captured_dt is None or kickoff_dt is None
        or captured_dt > now
        or now - captured_dt > timedelta(hours=6)
        or kickoff_dt <= now
    ):
        base["odds_status"] = "stale_or_not_applicable"
        base["warning"] += " Cote périmée, horodatage invalide ou match déjà commencé."
        return base

    raw_odds = odds_entry.get("odds") or {}
    if not isinstance(raw_odds, dict):
        base["odds_status"] = "invalid_format"
        return base
    normalized = {}
    accepted_markets = {"match winner", "1x2", "match result"}
    for side in ("home", "draw", "away"):
        item = raw_odds.get(side)
        if isinstance(item, dict):
            raw_odd = item.get("odd")
            market = str(item.get("market") or "Match Winner").strip().casefold()
            bookmaker = item.get("bookmaker")
        else:
            raw_odd, bookmaker, market = item, None, "match winner"
        if market not in accepted_markets:
            continue
        try:
            odd = float(raw_odd)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(odd) and odd > 1:
            normalized[side] = {
                "odd": odd, "bookmaker": bookmaker, "market": "Match Winner"
            }
    if set(normalized) != {"home", "draw", "away"}:
        base["odds_status"] = "incomplete_1x2"
        base["warning"] += " Les trois issues 1N2 ne sont pas présentes : aucune EV n'est calculée."
        return base

    source = odds_entry.get("source") or "Unknown odds source"
    candidates = []
    for key, side, label, probability in valid:
        item = normalized[side]
        odd = item["odd"]
        ev = probability * odd - 1.0
        edge = probability - 1.0 / odd
        candidates.append((ev, key, side, label, probability, odd, item, edge))
    ev, key, side, label, probability, odd, item, edge = max(candidates, key=lambda x: x[0])

    base.update({
        "real_odds_available": True,
        "odds_status": "fresh",
        "odds_source": source,
        "odds_captured_at": captured_dt.isoformat(),
        "odds_1x2": normalized,
        "exploratory_candidate": {
            "market": key,
            "selection": label,
            "probability_percent": round(probability * 100, 2),
            "decimal_odds": odd,
            "bookmaker": item.get("bookmaker"),
            "exploratory_expected_return_percent": round(ev * 100, 2),
            "exploratory_edge_percent": round(edge * 100, 2),
        },
        "exploratory_expected_return_percent": round(ev * 100, 2),
        "exploratory_edge_percent": round(edge * 100, 2),
    })
    if not calibrated:
        base["status"] = "model_uncalibrated_no_value_call"
        base["warning"] += (
            f" Prix frais fournis par {source}. EV exploratoire {ev * 100:.2f}% : "
            "non utilisable comme recommandation sans calibration validée."
        )
        return base
    if history_n < 30:
        base["status"] = "insufficient_history_no_value_call"
        return base

    base.update({
        "market": key,
        "selection": label,
        "probability": round(probability, 6),
        "probability_percent": round(probability * 100, 2),
        "fair_odds_no_margin": round(1.0 / probability, 3) if probability > 0 else None,
        "real_odds": odd,
        "odds_bookmaker": item.get("bookmaker"),
        "expected_return_percent": round(ev * 100, 2),
        "edge_percent": round(edge * 100, 2),
    })
    if ev >= 0.03:
        base["status"] = "value_potential"
        base["value_bet_permitted"] = True
        base["ranking_score"] = round(ev * min(1.0, history_n / 40.0), 6)
        base["warning"] += " Potentiel statistique soumis à vérification ; aucun gain garanti."
    else:
        base["status"] = "odds_available_but_value_threshold_not_met"
    return base



def is_european_odds_competition(value) -> bool:
    """N'accepte que les compétitions européennes pour les cotes."""
    import re

    label = str(value or "").strip().casefold()
    if not label:
        return False

    # Exclure les confédérations non européennes, quel que soit le pays indiqué.
    if re.search(r"\b(?:afc|caf|conmebol|concacaf|ofc)\b", label):
        return False

    if any(marker in label for marker in (
        "asia", "africa", "oceania", "south america", "north america",
        "copa libertadores", "copa sudamericana",
    )):
        return False

    # Une compétition internationale doit être explicitement européenne.
    if "international" in label:
        if not any(marker in label for marker in (
            "uefa", "european championship", "euro championship",
            "european qualifiers",
        )):
            return False

    return is_european_competition(value)



def odds_competition_priority(value) -> int:
    """Priorise les grandes ligues sans confondre les pays."""
    label = str(value or "").strip().casefold()
    parts = [part.strip() for part in label.split("·")]
    competition = parts[-1] if parts else label
    country = parts[0] if len(parts) > 1 else ""

    excluded = (
        "premier league cup", "youth", "u19", "u-19",
        "u18", "u-18", "u21", "u-21", "u23", "u-23",
        "women", "féminin", "feminin", "frauen",
        "reserve", "reservas",
    )
    if any(token in competition for token in excluded):
        return 3

    if any(token in competition for token in (
        "uefa champions league",
        "uefa europa league",
        "uefa conference league",
    )):
        return 0

    # "Premier League" ne suffit pas : on vérifie aussi le pays.
    if competition == "premier league":
        english_names = {
            "angleterre", "england", "royaume-uni",
            "royaume uni", "united kingdom", "great britain",
            "uk", "gb",
        }
        if country and country not in english_names:
            return 3
        return 1

    top_leagues = {
        "la liga", "serie a", "bundesliga", "ligue 1",
        "eredivisie", "primeira liga", "liga portugal",
        "liga portugal betclic",
    }
    if competition in top_leagues:
        return 1

    second_tier = {
        "championship", "2. bundesliga", "ligue 2", "serie b",
        "scottish premiership", "belgian pro league",
        "jupiler pro league", "turkiye super lig",
        "turkish super lig", "allsvenskan", "eliteserien",
    }
    if competition in second_tier:
        return 2

    return 3
