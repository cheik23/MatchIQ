"""Alias-aware, read-only audit of MatchIQ historical results."""
from __future__ import annotations

import os
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable


@lru_cache(maxsize=131072)
def _normalize_name_cached(raw: str) -> str:
    text = unicodedata.normalize("NFKD", raw)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def normalize_name(value: Any) -> str:
    """Normalisation pure, mémoïsée : même valeur, même résultat.

    `canonical_team` est appelée pour chaque ligne historique à chaque
    prédiction ; sans cache, cette normalisation dominait le coût du scan.
    """
    return _normalize_name_cached(str(value or ""))


_LIGUE1_ALIASES = {
    "paris saint germain fc": "paris saint germain",
    "paris saint germain": "paris saint germain",
    "paris sg": "paris saint germain",
    "psg": "paris saint germain",
    "olympique de marseille": "marseille",
    "olympique marseille": "marseille",
    "marseille": "marseille",
    "om": "marseille",
    "as monaco fc": "monaco",
    "as monaco": "monaco",
    "monaco": "monaco",
    "racing club de lens": "lens",
    "rc lens": "lens",
    "lens": "lens",
    "rc strasbourg alsace": "strasbourg",
    "rc strasbourg": "strasbourg",
    "strasbourg": "strasbourg",
    "stade rennais fc 1901": "rennes",
    "stade rennais": "rennes",
    "rennes": "rennes",
    "montpellier hsc": "montpellier",
    "montpellier": "montpellier",
    "stade de reims": "reims",
    "reims": "reims",
    "fc nantes": "nantes",
    "nantes": "nantes",
    "toulouse fc": "toulouse",
    "toulouse": "toulouse",
    "lille osc": "lille",
    "lille": "lille",
    "angers sco": "angers",
    "angers": "angers",
    "aj auxerre": "auxerre",
    "auxerre": "auxerre",
    "stade brestois 29": "brest",
    "brest": "brest",
    "le havre ac": "le havre",
    "le havre": "le havre",
    "fc lorient": "lorient",
    "lorient": "lorient",
    "fc metz": "metz",
    "metz": "metz",
    "clermont foot 63": "clermont",
    "clermont": "clermont",
    "as saint etienne": "saint etienne",
    "st etienne": "saint etienne",
    "saint etienne": "saint etienne",
    "ac ajaccio": "ajaccio",
    "ajaccio": "ajaccio",
    "estac troyes": "troyes",
    "es troyes ac": "troyes",
    "troyes": "troyes",
}


_ITALY_SERIE_A_ALIASES = {
    "acf fiorentina": "fiorentina",
    "atalanta bc": "atalanta",
}

_BRAZIL_SERIE_A_ALIASES = {
    "atletico mg": "atletico mineiro",
    "atletico mineiro": "atletico mineiro",
    "ca mineiro": "atletico mineiro",
    "clube atletico mineiro": "atletico mineiro",
    "cruzeiro": "cruzeiro",
    "cruzeiro ec": "cruzeiro",
}


@lru_cache(maxsize=65536)
def _canonical_team_cached(raw: str, family: str | None) -> str:
    key = _normalize_name_cached(raw)

    # Aliases are competition-specific to prevent false cross-league matches.
    if family in {"ligue 1", "france ligue 1"}:
        return _LIGUE1_ALIASES.get(key, key)

    if family in {"italy serie a", "serie a", "italian serie a"}:
        return _ITALY_SERIE_A_ALIASES.get(key, key)

    if family == "brazil serie a":
        return _BRAZIL_SERIE_A_ALIASES.get(key, key)

    return key


def canonical_team(name: Any, family: str | None) -> str:
    return _canonical_team_cached(str(name or ""), family)


def parse_match_date(value: Any) -> str | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        return parsed.date().isoformat()
    except (ValueError, TypeError, OverflowError):
        try:
            return date.fromisoformat(str(value)[:10]).isoformat()
        except (ValueError, TypeError):
            return None


def _as_int(value: Any) -> int | None:
    try:
        if value is None or str(value).strip() == "":
            return None
        number = float(value)
        return int(number) if number.is_integer() else None
    except (ValueError, TypeError, OverflowError):
        return None


def audit_historical_rows(rows: Iterable[dict[str, Any]], today: date | None = None) -> dict[str, Any]:
    """Compute conservative duplicate and coverage metrics without changing rows."""
    from backend.app.prediction_engine import _competition_family

    today = today or date.today()
    rows = list(rows)
    valid_rows: list[dict[str, Any]] = []
    invalid_date = invalid_teams_scores = future_scored = 0
    for original in rows:
        row = dict(original)
        family = _competition_family(row.get("competition"))
        day = parse_match_date(row.get("kickoff"))
        home = canonical_team(row.get("home_team"), family)
        away = canonical_team(row.get("away_team"), family)
        hs = _as_int(row.get("home_score"))
        aws = _as_int(row.get("away_score"))
        if day is None:
            invalid_date += 1
            continue
        if not family or not home or not away or hs is None or aws is None:
            invalid_teams_scores += 1
            continue
        if date.fromisoformat(day) > today:
            future_scored += 1
            continue
        row["_audit_family"] = family
        row["_audit_day"] = day
        row["_audit_home"] = home
        row["_audit_away"] = away
        row["_audit_hs"] = hs
        row["_audit_aws"] = aws
        valid_rows.append(row)

    exact_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    identity_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    family_rows = Counter()
    family_teams: dict[str, set[str]] = defaultdict(set)
    earliest: dict[str, str] = {}
    latest: dict[str, str] = {}

    for row in valid_rows:
        family, day = row["_audit_family"], row["_audit_day"]
        home, away = row["_audit_home"], row["_audit_away"]
        hs, aws = row["_audit_hs"], row["_audit_aws"]
        identity = (family, day, home, away)
        exact = (*identity, hs, aws)
        exact_groups[exact].append(row)
        identity_groups[identity].append(row)
        family_rows[family] += 1
        family_teams[family].update((home, away))
        earliest[family] = min(day, earliest.get(family, day))
        latest[family] = max(day, latest.get(family, day))

    duplicate_groups = [(key, group) for key, group in exact_groups.items() if len(group) > 1]
    conflict_groups = [
        (key, group) for key, group in identity_groups.items()
        if len({(r["_audit_hs"], r["_audit_aws"]) for r in group}) > 1
    ]
    inter_source = [
        (key, group) for key, group in duplicate_groups
        if len({str(r.get("data_source") or "(source inconnue)") for r in group}) > 1
    ]
    extra_rows = sum(len(group) - 1 for _, group in duplicate_groups)
    estimated_unique = len(valid_rows) - extra_rows

    per_family = {}
    for family in sorted(family_rows):
        family_exact = sum(
            1 for key in exact_groups if key[0] == family
        )
        family_extra = sum(
            len(group) - 1
            for key, group in duplicate_groups if key[0] == family
        )
        per_family[family] = {
            "rows": family_rows[family],
            "estimated_unique_matches": family_exact,
            "extra_duplicate_rows": family_extra,
            "normalized_teams": len(family_teams[family]),
            "first_date": earliest.get(family),
            "last_date": latest.get(family),
        }

    return {
        "raw_scored_rows": len(rows),
        "eligible_rows": len(valid_rows),
        "invalid_dates": invalid_date,
        "invalid_teams_or_scores": invalid_teams_scores,
        "future_scored_rows_excluded": future_scored,
        "duplicate_groups": len(duplicate_groups),
        "extra_duplicate_rows": extra_rows,
        "inter_source_duplicate_groups": len(inter_source),
        "conflicting_score_groups": len(conflict_groups),
        "estimated_unique_matches": estimated_unique,
        "first_date": min((r["_audit_day"] for r in valid_rows), default=None),
        "last_date": max((r["_audit_day"] for r in valid_rows), default=None),
        "per_family": per_family,
        "duplicate_examples": [
            {
                "family": key[0], "date": key[1], "home": key[2],
                "away": key[3], "home_score": key[4], "away_score": key[5],
                "sources": sorted({str(r.get("data_source") or "?") for r in group}),
            }
            for key, group in inter_source[:30]
        ],
    }


def audit_historical_database(db_path: str | Path | None = None) -> dict[str, Any]:
    root = Path(__file__).resolve().parents[2]
    configured = os.environ.get("MATCHIQ_DB_PATH")
    path = Path(db_path or configured or (root / "backend" / "matchiq.sqlite3")).expanduser()
    if path.is_dir():
        path = path / "matchiq.sqlite3"
    if not path.exists():
        raise FileNotFoundError(f"Base MatchIQ introuvable : {path}")
    uri = f"file:{path.resolve()}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute(
            """SELECT competition, home_team, away_team, kickoff,
                      home_score, away_score, data_source
               FROM historical_matches
               WHERE home_score IS NOT NULL AND away_score IS NOT NULL"""
        )]
    result = audit_historical_rows(rows)
    result["database_path"] = str(path.resolve())
    return result


def print_historical_quality_audit() -> dict[str, Any]:
    result = audit_historical_database()
    print("\n--- AUDIT QUALITÉ CORRIGÉ : NORMALISATION DES ALIAS ---")
    print(f"Lignes historiques avec score : {result['raw_scored_rows']}")
    print(f"Lignes exploitables avant déduplication : {result['eligible_rows']}")
    print(f"Matchs distincts estimés après alias/déduplication : {result['estimated_unique_matches']}")
    print(f"Groupes de doublons exacts : {result['duplicate_groups']}")
    print(f"Lignes supplémentaires détectées : {result['extra_duplicate_rows']}")
    print(f"Groupes dupliqués entre sources : {result['inter_source_duplicate_groups']}")
    print(f"Groupes avec scores contradictoires : {result['conflicting_score_groups']}")
    print(f"Dates invalides : {result['invalid_dates']}")
    print(f"Équipes/scores invalides : {result['invalid_teams_or_scores']}")
    print(f"Matchs datés dans le futur exclus : {result['future_scored_rows_excluded']}")
    print(f"Période retenue : {result['first_date']} → {result['last_date']}")
    print("\nCouverture corrigée par famille (noms d'équipes normalisés) :")
    print("Famille | lignes éligibles | matchs distincts estimés | équipes normalisées | première date | dernière date")
    for family, values in result["per_family"].items():
        print(
            f"{family} | {values['rows']} | {values['estimated_unique_matches']} | "
            f"{values['normalized_teams']} | {values['first_date']} | {values['last_date']}"
        )
    if result["duplicate_examples"]:
        print("\nExemples de doublons inter-sources :")
        for item in result["duplicate_examples"][:10]:
            print(
                f"- {item['family']} | {item['date']} | "
                f"{item['home']} {item['home_score']}-{item['away_score']} {item['away']} | "
                f"sources={', '.join(item['sources'])}"
            )
    print("Base SQLite consultée en lecture seule : aucune ligne modifiée.\n")
    return result
