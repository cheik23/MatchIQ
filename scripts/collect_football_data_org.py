#!/usr/bin/env python3
"""Collecte les calendriers, scores retardés et classements football-data.org.

Pré-requis :
  export FOOTBALL_DATA_TOKEN="jeton fourni par football-data.org"
  python scripts/collect_football_data_org.py --all-seven --acknowledge-terms

Le plan gratuit ne fournit pas de scores live ni de statistiques avancées.
La base de staging est indépendante de backend/matchiq.sqlite3.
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
from backend.app.football_data_org_collector import (
    TOP_SEVEN_CODES,
    FootballDataOrgClient,
    collect_competition,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="football-data.org v4 → MatchIQ current-season staging"
    )
    parser.add_argument(
        "--all-seven", action="store_true",
        help="Collecter les sept championnats européens ciblés",
    )
    parser.add_argument(
        "--competition", action="append", choices=TOP_SEVEN_CODES,
        help="Code de compétition (option répétable)",
    )
    parser.add_argument(
        "--no-standings", action="store_true",
        help="Ne pas télécharger les classements (un seul appel par ligue)",
    )
    parser.add_argument(
        "--acknowledge-terms",
        action="store_true",
        help="Confirmer la lecture des conditions, l'usage pour une seule application et l'attribution",
    )
    parser.add_argument(
        "--staging-db", help="Chemin SQLite dédié à cette source"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.acknowledge_terms:
        print(
            "Collecte bloquée : lis les conditions officielles. La clé est "
            "réservée à une seule application, doit rester secrète et "
            "l'attribution Football-Data.org doit être visible. Confirme "
            "avec --acknowledge-terms.",
            file=sys.stderr,
        )
        return 2
    if args.all_seven == bool(args.competition):
        print(
            "Choisis --all-seven ou au moins un --competition.",
            file=sys.stderr,
        )
        return 2
    token = os.getenv("FOOTBALL_DATA_TOKEN", "").strip()
    if not token:
        print(
            "FOOTBALL_DATA_TOKEN absent. Enregistre d'abord ton jeton dans "
            "l'environnement ; ne le colle pas dans le terminal partagé.",
            file=sys.stderr,
        )
        return 2

    codes = TOP_SEVEN_CODES if args.all_seven else tuple(args.competition or ())
    default_staging = (
        Path.home() / ".local" / "state" / "matchiq"
        / "football-data-org-current-staging.sqlite3"
    )
    configured = os.getenv("MATCHIQ_FOOTBALL_DATA_ORG_STAGING_DB")
    store = StagingStore(args.staging_db or configured or default_staging)

    reports = []
    failed = []
    try:
        with FootballDataOrgClient(token) as client:
            for code in codes:
                try:
                    report = collect_competition(
                        client,
                        store,
                        competition_code=code,
                        include_standings=not args.no_standings,
                    )
                    reports.append(report.__dict__)
                    print(json.dumps(report.__dict__, ensure_ascii=False))
                except Exception as exc:
                    # A failed competition is visible but does not erase
                    # the completed observations from previous competitions.
                    failed.append({"competition_code": code,
                                   "error": f"{type(exc).__name__}: {exc}"})
                    print(json.dumps(failed[-1], ensure_ascii=False),
                          file=sys.stderr)
                    if "429" in str(exc):
                        break
    except Exception as exc:
        print(f"Échec du client : {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({
        "completed_competitions": len(reports),
        "failed_competitions": failed,
        "staging": store.counts(),
        "path": str(store.path),
        "scores": "delayed_on_free_tier",
    }, ensure_ascii=False, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
