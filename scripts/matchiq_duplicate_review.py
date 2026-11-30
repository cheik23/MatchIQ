import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from itertools import combinations
from pathlib import Path

from backend.app.prediction_engine import _competition_family

DB = Path.home() / "MatchIQ/backend/matchiq.sqlite3"

def norm(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(c for c in value if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))

L1_ALIASES = {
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

def canonical_team(name, family):
    key = norm(name)
    return L1_ALIASES.get(key, key) if family == "ligue 1" else key

def parse_date(value):
    try:
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        ).date().isoformat()
    except (TypeError, ValueError):
        return None

def main():
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("""
            SELECT id, competition, home_team, away_team, kickoff,
                   home_score, away_score, data_source
            FROM historical_matches
            WHERE home_score IS NOT NULL AND away_score IS NOT NULL
        """)]

    exact_groups = defaultdict(list)
    identity_groups = defaultdict(list)
    team_names = defaultdict(set)
    family_rows = Counter()
    invalid = 0

    for row in rows:
        family = _competition_family(row["competition"])
        day = parse_date(row["kickoff"])
        home = canonical_team(row["home_team"], family)
        away = canonical_team(row["away_team"], family)

        if not family or not day or not home or not away:
            invalid += 1
            continue

        identity = (family, day, home, away)
        exact_key = (
            identity, str(row["home_score"]), str(row["away_score"])
        )

        exact_groups[exact_key].append(row)
        identity_groups[identity].append(row)
        family_rows[family] += 1
        team_names[family].update((home, away))

    duplicates = [
        (key, group) for key, group in exact_groups.items()
        if len(group) > 1
    ]
    conflicts = [
        (key, group) for key, group in identity_groups.items()
        if len({
            (str(r["home_score"]), str(r["away_score"]))
            for r in group
        }) > 1
    ]

    extra_rows = sum(len(group) - 1 for _, group in duplicates)
    inter_source_groups = [
        (key, group) for key, group in duplicates
        if len({
            r["data_source"] or "(source inconnue)" for r in group
        }) > 1
    ]

    print("===== AUDIT GLOBAL DES DOUBLONS =====")
    print(f"Lignes historiques avec score : {len(rows)}")
    print(f"Lignes non identifiables exclues du rapprochement : {invalid}")
    print(f"Groupes de doublons exacts : {len(duplicates)}")
    print(f"Lignes supplémentaires dans ces groupes : {extra_rows}")
    print(f"Groupes présents dans plusieurs sources : {len(inter_source_groups)}")
    print(f"Groupes avec scores contradictoires : {len(conflicts)}")

    print("\n===== DOUBLONS PAR PAIRE DE SOURCES =====")
    source_pairs = Counter()
    for _, group in inter_source_groups:
        sources = sorted({
            str(r["data_source"] or "(source inconnue)")
            for r in group
        })
        for a, b in combinations(sources, 2):
            source_pairs[(a, b)] += 1

    for (a, b), count in source_pairs.most_common():
        print(f"{a} / {b}: {count} groupes")

    print("\n===== COUVERTURE PAR FAMILLE =====")
    unique_by_family = defaultdict(set)
    for ((family, day, home, away), hs, aws), group in exact_groups.items():
        unique_by_family[family].add((day, home, away, hs, aws))

    for family in sorted(family_rows):
        print(
            f"{family}: lignes={family_rows[family]}, "
            f"matchs distincts estimés={len(unique_by_family[family])}, "
            f"équipes normalisées={len(team_names[family])}"
        )

    print("\n===== EXEMPLES DE DOUBLONS =====")
    for (identity, hs, aws), group in inter_source_groups[:30]:
        family, day, home, away = identity
        sources = ", ".join(sorted({
            str(r["data_source"] or "?") for r in group
        }))
        print(
            f"{family} | {day} | {home} {hs}-{aws} {away} "
            f"| sources: {sources}"
        )

    print("\n===== CONFLITS DE SCORES =====")
    for identity, group in conflicts[:30]:
        family, day, home, away = identity
        results = sorted({
            f"{r['home_score']}-{r['away_score']} "
            f"({r['data_source']})"
            for r in group
        })
        print(f"{family} | {day} | {home} - {away} : {' ; '.join(results)}")

    print("\nAudit terminé : SQLite ouverte en lecture seule.")

if __name__ == "__main__":
    main()
