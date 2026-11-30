#!/usr/bin/env python3
"""Collecte les sept championnats européens depuis open-matchday.

Exemple :
  python scripts/collect_top_seven_leagues.py --season 2627 --all-seven --acknowledge-noncommercial-terms

Important : la compilation est réservée à un usage informatif/non commercial.
Les conditions des fournisseurs amont continuent de s'appliquer.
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
from backend.app.open_matchday_collector import (
    LEAGUES_BY_CODE,
    OpenMatchdayClient,
    collect_top_seven,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Collecte Open-Matchday pour les 7 grands championnats européens"
    )
    parser.add_argument("--season", default="2627", help="Code de saison, ex. 2627 pour 2026/27")
    parser.add_argument(
        "--league",
        action="append",
        choices=sorted(LEAGUES_BY_CODE),
        help="Limiter à une ligue (option répétable). Sans cette option, les 7 ligues sont collectées.",
    )
    parser.add_argument(
        "--all-seven",
        action="store_true",
        help="Confirmer explicitement la collecte des 7 ligues.",
    )
    parser.add_argument(
        "--acknowledge-noncommercial-terms",
        action="store_true",
        help="Confirmer la lecture des conditions non commerciales et des droits amont.",
    )
    parser.add_argument("--staging-db", help="Chemin SQLite dédié à cette source non commerciale")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.acknowledge_noncommercial_terms:
        print(
            "Collecte bloquée : relisez les conditions open-matchday et les droits des fournisseurs, "
            "puis relancez avec --acknowledge-noncommercial-terms pour un usage non commercial.",
            file=sys.stderr,
        )
        return 2
    if args.all_seven and args.league:
        print("Choisissez --all-seven ou --league, pas les deux.", file=sys.stderr)
        return 2
    if not args.all_seven and not args.league:
        print("Indiquez --all-seven ou au moins un --league.", file=sys.stderr)
        return 2

    default_staging = (
        Path.home()
        / ".local"
        / "state"
        / "matchiq"
        / "open-matchday-noncommercial-staging.sqlite3"
    )
    configured = os.getenv("MATCHIQ_OPEN_MATCHDAY_STAGING_DB")
    store = StagingStore(args.staging_db or configured or default_staging)
    league_codes = tuple(args.league) if args.league else None

    try:
        with OpenMatchdayClient() as client:
            reports = collect_top_seven(
                client,
                store,
                season_code=args.season,
                league_codes=league_codes,
            )
    except Exception as exc:
        print(f"Échec de collecte : {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(json.dumps([report.__dict__ for report in reports], ensure_ascii=False, indent=2))
    print(json.dumps(store.counts(), ensure_ascii=False, indent=2))
    print(f"Staging local : {store.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
