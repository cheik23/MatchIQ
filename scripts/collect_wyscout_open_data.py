#!/usr/bin/env python3
"""Collecteur des événements historiques Wyscout sous CC BY 4.0.

Exemples :
  python scripts/collect_wyscout_open_data.py --list
  python scripts/collect_wyscout_open_data.py --league FRA1 --limit 3
  python scripts/collect_wyscout_open_data.py --all-seven --limit 10
  python scripts/collect_wyscout_open_data.py --match-id 1694390
  python scripts/collect_wyscout_open_data.py --all-seven --refresh

Le corpus événementiel ne comprend que cinq des sept championnats domestiques
et les saisons indiquées dans le dépôt (principalement 2017/18). Il ne s'agit
pas d'un tracking vidéo continu.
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
from backend.app.wyscout_open_data_collector import (
    LEAGUE_FILE_ALIASES,
    WyscoutOpenDataClient,
    collect_wyscout_open_data,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Wyscout Open Event Dataset → MatchIQ staging")
    parser.add_argument("--list", action="store_true", help="Lister les compétitions et matchs publiés")
    parser.add_argument("--league", action="append", choices=sorted(LEAGUE_FILE_ALIASES), help="Filtrer une ligue (option répétable)")
    parser.add_argument("--all-seven", action="store_true", help="Parcourir les matchs publiés pour les 7 ligues (5 ont des événements)")
    parser.add_argument("--match-id", type=int, help="Collecter un match précis")
    parser.add_argument("--limit", type=int, help="Limiter le nombre de matchs pour un pilote")
    parser.add_argument("--no-metadata", action="store_true", help="Ne pas télécharger les fichiers joueurs et équipes")
    parser.add_argument("--refresh", action="store_true", help="Re-télécharger même si le match est déjà présent")
    parser.add_argument("--staging-db", help="Chemin SQLite dédié")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    modes = sum(bool(value) for value in (args.list, args.all_seven, args.match_id is not None, args.league))
    if modes != 1:
        print("Choisissez exactement un mode : --list, --all-seven, --league ou --match-id.", file=sys.stderr)
        return 2
    if args.list and args.limit:
        print("--limit ne s'utilise pas avec --list.", file=sys.stderr)
        return 2

    default_staging = Path.home() / ".local" / "state" / "matchiq" / "wyscout-research-staging.sqlite3"
    configured = os.getenv("MATCHIQ_WYSCOUT_STAGING_DB")
    store = StagingStore(args.staging_db or configured or default_staging)

    with WyscoutOpenDataClient() as client:
        if args.list:
            index = client.fetch_index()
            summary = {}
            for entry in index:
                key = entry.source_file.replace("matches_", "").removesuffix(".json")
                summary[key] = summary.get(key, 0) + 1
            print(json.dumps({"matches": len(index), "competitions": summary}, ensure_ascii=False, indent=2))
            return 0
        try:
            reports = collect_wyscout_open_data(
                client,
                store,
                league_codes=tuple(args.league) if args.league else None,
                match_id=args.match_id,
                limit=args.limit,
                include_metadata=not args.no_metadata,
                refresh=args.refresh,
            )
        except Exception as exc:
            print(f"Échec : {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1

    print(json.dumps(reports.__dict__, ensure_ascii=False, indent=2))
    print(json.dumps(store.counts(), ensure_ascii=False, indent=2))
    print(f"Staging local : {store.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
