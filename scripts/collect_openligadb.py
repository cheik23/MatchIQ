#!/usr/bin/env python3
"""Collecte incrémentale OpenLigaDB vers la base de staging MatchIQ.

Exemples:
  python scripts/collect_openligadb.py --discover --season 2026
  python scripts/collect_openligadb.py --league bl1 --season 2026
  python scripts/collect_openligadb.py --league bl1 --season 2026 --match-details
  python scripts/collect_openligadb.py --league bl1 --season 2026 --full-refresh

Ce script ne touche jamais à backend/matchiq.sqlite3.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.collection_engine import StagingStore
from backend.app.openligadb_collector import (
    OpenLigaDBClient,
    collect_league_season,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collecteur OpenLigaDB MatchIQ")
    parser.add_argument("--season", type=int, required=True, help="Année de départ de saison, ex. 2026")
    parser.add_argument("--league", help="Code de compétition, ex. bl1")
    parser.add_argument("--discover", action="store_true", help="Lister les compétitions football disponibles")
    parser.add_argument("--match-details", action="store_true", help="Ajouter un appel détaillé pour chaque match modifié")
    parser.add_argument("--full-refresh", action="store_true", help="Ignorer les checkpoints et recharger toutes les journées")
    parser.add_argument("--staging-db", help="Chemin SQLite de staging séparé (jamais la DB MatchIQ)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.discover and not args.league:
        print("Erreur : indique --league CODE ou --discover.", file=sys.stderr)
        return 2

    default_staging = Path.home() / ".local" / "state" / "matchiq" / "openligadb-staging.sqlite3"
    configured_staging = __import__("os").getenv("MATCHIQ_OPENLIGADB_STAGING_DB")
    store = StagingStore(args.staging_db or configured_staging or default_staging)
    with OpenLigaDBClient() as client:
        if args.discover:
            leagues = client.fetch_available_leagues(args.season)
            print(json.dumps(leagues, ensure_ascii=False, indent=2))
            if not args.league:
                print(f"\n{len(leagues)} compétitions football retournées pour {args.season}.")
                print(f"Staging local : {store.path}")
                return 0

        report = collect_league_season(
            client,
            store,
            league_shortcut=args.league,
            season=args.season,
            include_match_details=args.match_details,
            full_refresh=args.full_refresh,
        )

    print(json.dumps(report.__dict__, ensure_ascii=False, indent=2))
    print(json.dumps(store.counts(), ensure_ascii=False, indent=2))
    print(f"Staging local : {store.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
