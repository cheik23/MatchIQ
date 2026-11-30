#!/usr/bin/env python3
"""Collecteur privé des fichiers StatsBomb Open Data vers MatchIQ staging.

Exemples:
  python scripts/collect_statsbomb_open_data.py --list
  python scripts/collect_statsbomb_open_data.py --competition-id 2 --season-id 27
  python scripts/collect_statsbomb_open_data.py --competition-id 2 --season-id 27 --with-360

Utiliser ces données dans le cadre prévu par les conditions StatsBomb. Ce script
ne publie ni ne redistribue les fichiers collectés.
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
from backend.app.statsbomb_collector import (
    StatsBombOpenDataClient,
    collect_competition_season,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collecteur StatsBomb Open Data MatchIQ")
    parser.add_argument("--list", action="store_true", help="Afficher les compétitions/saisons publiées")
    parser.add_argument("--competition-id", type=int, help="Identifiant competition_id du catalogue")
    parser.add_argument("--season-id", type=int, help="Identifiant season_id du catalogue")
    parser.add_argument("--with-360", action="store_true", help="Télécharger aussi les fichiers 360 présents")
    parser.add_argument("--staging-db", help="Chemin SQLite de staging séparé")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.list and (args.competition_id is None or args.season_id is None):
        print("Erreur : indique --list ou les deux identifiants --competition-id et --season-id.", file=sys.stderr)
        return 2

    default_staging = Path.home() / ".local" / "state" / "matchiq" / "statsbomb-research-staging.sqlite3"
    configured_staging = __import__("os").getenv("MATCHIQ_STATSBOMB_STAGING_DB")
    store = StagingStore(args.staging_db or configured_staging or default_staging)
    with StatsBombOpenDataClient() as client:
        if args.list:
            print(json.dumps(client.fetch_competitions(), ensure_ascii=False, indent=2))
            if args.competition_id is None and args.season_id is None:
                return 0
        if args.competition_id is None or args.season_id is None:
            return 2

        report = collect_competition_season(
            client,
            store,
            competition_id=args.competition_id,
            season_id=args.season_id,
            include_three_sixty=args.with_360,
        )

    print(json.dumps(report.__dict__, ensure_ascii=False, indent=2))
    print(json.dumps(store.counts(), ensure_ascii=False, indent=2))
    print(f"Staging local : {store.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
