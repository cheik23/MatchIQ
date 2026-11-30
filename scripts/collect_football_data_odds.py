#!/usr/bin/env python3
"""Collecte les résultats/stats/cotes Football-Data pour les sept championnats.

Usage ponctuel :
  python scripts/collect_football_data_odds.py --all-seven --season 2627 --acknowledge-personal-noncommercial-terms

Archives :
  python scripts/collect_football_data_odds.py --all-seven --all-seasons --acknowledge-personal-noncommercial-terms

Les cotes et statistiques peuvent manquer selon la ligue et la saison.
Conserver attribution et conditions ; aucune redistribution n'est effectuée.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.collection_engine import StagingStore
from backend.app.football_data_collector import (
    LEAGUES_BY_CODE,
    TOP_SEVEN,
    FootballDataClient,
    collect_league_season,
    season_codes_between,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Football-Data.co.uk → MatchIQ staging")
    parser.add_argument("--all-seven", action="store_true", help="Collecter les sept ligues")
    parser.add_argument("--league", action="append", choices=sorted(LEAGUES_BY_CODE), help="Ligue ciblée (option répétable)")
    parser.add_argument("--season", action="append", help="Saison, ex. 2627 ; option répétable")
    parser.add_argument("--all-seasons", action="store_true", help="Essayer toutes les saisons 1993/94 à 2026/27 ; les absences sont consignées")
    parser.add_argument("--acknowledge-personal-noncommercial-terms", action="store_true", help="Confirmer l'usage personnel/non commercial et la vérification des conditions amont")
    parser.add_argument("--staging-db", help="Chemin SQLite dédié à cette source")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.acknowledge_personal_noncommercial_terms:
        print(
            "Collecte bloquée : relisez les notes et conditions Football-Data, "
            "confirmez l'usage personnel/non commercial, puis relancez avec "
            "--acknowledge-personal-noncommercial-terms.",
            file=sys.stderr,
        )
        return 2
    if args.all_seven == bool(args.league):
        print("Choisissez --all-seven ou au moins un --league.", file=sys.stderr)
        return 2
    if args.all_seasons and args.season:
        print("Choisissez --all-seasons ou --season, pas les deux.", file=sys.stderr)
        return 2
    if args.all_seasons:
        seasons = season_codes_between(1993, 2026)
    else:
        seasons = tuple(args.season or ("2627",))
    for season in seasons:
        from backend.app.football_data_collector import validate_season_code
        validate_season_code(season)

    league_codes = (
        tuple(league.code for league in TOP_SEVEN)
        if args.all_seven
        else tuple(args.league or ())
    )
    default_staging = Path.home() / ".local" / "state" / "matchiq" / "football-data-personal-noncommercial-staging.sqlite3"
    configured = os.getenv("MATCHIQ_FOOTBALL_DATA_STAGING_DB")
    store = StagingStore(args.staging_db or configured or default_staging)

    reports = []
    try:
        with FootballDataClient() as client:
            for season in seasons:
                for league_code in league_codes:
                    report = collect_league_season(
                        client,
                        store,
                        league_code=league_code,
                        season_code=season,
                    )
                    reports.append(report.__dict__)
                    print(json.dumps(report.__dict__, ensure_ascii=False))
    except Exception as exc:
        print(f"Échec : {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({"reports": len(reports), "staging": store.counts(), "path": str(store.path)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
