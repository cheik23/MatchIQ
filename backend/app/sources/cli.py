"""CLI locale et lisible pour la collecte multi-sources MatchIQ.

Usages :
    python -m backend.app.sources.cli audit
    python -m backend.app.sources.cli coverage [--json]
    python -m backend.app.sources.cli probe --source sportscore
    python -m backend.app.sources.cli collect --source openligadb --limit 20
    python -m backend.app.sources.cli collect --source football_charts
    python -m backend.app.sources.cli report --out reports/matchiq_v4/sources_coverage.json

Aucune commande ne modifie `backend/matchiq.sqlite3` : tout est écrit dans le
magasin de staging `backend/matchiq_sources.sqlite3`.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from backend.app.sources import store
from backend.app.sources.adapters import au_odds, football_charts, openligadb, sportscore, touchlinewire
from backend.app.sources.client import SourceClient, probe_headers

ADAPTERS = {
    openligadb.SOURCE_ID: openligadb,
    sportscore.SOURCE_ID: sportscore,
    football_charts.SOURCE_ID: football_charts,
    au_odds.SOURCE_ID: au_odds,
    touchlinewire.SOURCE_ID: touchlinewire,
}

PROBE_URLS = {
    "openligadb": "https://api.openligadb.de/getmatchdata/bl1/2026",
    "sportscore": "https://sportscore.com/api/widget/matches/?sport=football&limit=2&src=matchiq-local",
    "au_odds": "https://lucasfox.dev/odds-api/v1/latest?limit=2",
    "touchlinewire": "https://touchlinewire.com/api/v1/table",
    "football_charts": "https://zenodo.org/api/records/23348754",
}


def _client(source_id: str, conn) -> SourceClient:
    module = ADAPTERS[source_id]
    return SourceClient(source_id=source_id, base_url=getattr(module, "BASE_URL", ""), conn=conn)


def cmd_audit(args) -> int:
    conn = store.connect()
    store.register_default_sources(conn)
    rows = store.coverage(conn)
    print(f"Magasin de staging : {store.store_path().resolve()}")
    print(f"{'source':16s} {'actif':5s} {'quota/j':>8s} {'aujourdhui':>10s} {'matchs':>7s} "
          f"{'scores':>7s} {'events':>7s} {'cotes':>6s} {'compo':>6s} {'abs.':>5s}")
    for row in rows:
        print(f"{row['source_id']:16s} {str(row['enabled']):5s} "
              f"{str(row['daily_quota'] or '-'):>8s} {row['requests_today']:>10d} "
              f"{row['matches']:>7d} {row['matches_with_score']:>7d} {row['events']:>7d} "
              f"{row['odds_quotes']:>6d} {row['lineups']:>6d} {row['availability']:>5d}")
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


def cmd_coverage(args) -> int:
    conn = store.connect()
    rows = store.coverage(conn)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for row in rows:
        print(f"{row['display_name']}: matches={row['matches']} scores={row['matches_with_score']} "
              f"events={row['events']} standings={row['standings']} lineups={row['lineups']} "
              f"availability={row['availability']} odds={row['odds_quotes']}")
    return 0


def cmd_probe(args) -> int:
    url = PROBE_URLS.get(args.source)
    if not url:
        print(f"Source inconnue : {args.source}", file=sys.stderr)
        return 2
    info = probe_headers(url)
    print(json.dumps({"source": args.source, "url": url, **info}, ensure_ascii=False, indent=2,
                     default=str)[:4000])
    return 0 if info["status"] < 400 else 1


def cmd_collect(args) -> int:
    if args.source not in ADAPTERS:
        print(f"Source inconnue : {args.source}. Disponibles : {sorted(ADAPTERS)}", file=sys.stderr)
        return 2
    conn = store.connect()
    store.register_default_sources(conn)
    client = _client(args.source, conn)
    kwargs = {"dry_run": args.dry_run}
    if args.source == "openligadb":
        if args.limit:
            kwargs["limit"] = args.limit
        if args.seasons:
            kwargs["seasons"] = tuple(int(s) for s in args.seasons.split(","))
    elif args.source == "sportscore":
        kwargs["limit"] = args.limit or 30
        kwargs["detail_limit"] = args.detail or 0
    elif args.source == "football_charts":
        if args.limit:
            kwargs["max_rows"] = args.limit
    elif args.source == "au_odds":
        kwargs["limit"] = args.limit or 100
    try:
        stats = ADAPTERS[args.source].collect(conn, client, **kwargs)
    except store.SourceError as exc:
        print(json.dumps({"source": args.source, "status": "blocked", "error": str(exc)},
                         ensure_ascii=False, indent=2))
        return 1
    stats["status"] = "ok"
    stats["collected_at"] = datetime.now(timezone.utc).isoformat()
    stats["dry_run"] = args.dry_run
    print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_conflicts(args) -> int:
    conn = store.connect()
    stats = store.detect_main_conflicts(conn, args.main, source_id=args.source)
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM source_conflicts WHERE source_id=? ORDER BY kickoff_utc DESC LIMIT 50",
        (args.source,))]
    print(json.dumps({"source": args.source, "main_database": str(Path(args.main).resolve()),
                      "stats": stats, "conflicts_sample": rows},
                     ensure_ascii=False, indent=2)[:6000])
    return 0


def cmd_report(args) -> int:
    conn = store.connect()
    rows = store.coverage(conn)
    per_competition = [dict(r) for r in conn.execute(
        "SELECT source_id, competition_external, competition, country, season, COUNT(*) matches,"
        " SUM(CASE WHEN home_goals IS NOT NULL THEN 1 ELSE 0 END) with_score,"
        " MIN(kickoff_utc) first_kickoff, MAX(kickoff_utc) last_kickoff"
        " FROM source_matches GROUP BY source_id, competition_external, season"
        " ORDER BY source_id, matches DESC"
    )]
    conflicts = [dict(r) for r in conn.execute(
        "SELECT * FROM source_conflicts ORDER BY kickoff_utc DESC")]
    payload = {
        "report": "sources_coverage",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "store": str(store.store_path().resolve()),
        "sources": rows,
        "competitions": per_competition,
        "conflicts": conflicts,
        "totals": {
            "matches": sum(r["matches"] for r in rows),
            "matches_with_score": sum(r["matches_with_score"] for r in rows),
            "events": sum(r["events"] for r in rows),
            "odds_quotes": sum(r["odds_quotes"] for r in rows),
            "lineups": sum(r["lineups"] for r in rows),
            "availability": sum(r["availability"] for r in rows),
            "standings": sum(r["standings"] for r in rows),
            "conflicts": len(conflicts),
        },
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"écrit {out} ({len(per_competition)} compétitions)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="matchiq-sources", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    audit = sub.add_parser("audit", help="état du registre et du staging")
    audit.add_argument("--json", action="store_true")
    audit.set_defaults(func=cmd_audit)

    coverage = sub.add_parser("coverage", help="couverture réelle par source")
    coverage.add_argument("--json", action="store_true")
    coverage.set_defaults(func=cmd_coverage)

    probe = sub.add_parser("probe", help="test de connexion limité (1 requête)")
    probe.add_argument("--source", required=True, choices=sorted(PROBE_URLS))
    probe.set_defaults(func=cmd_probe)

    collect = sub.add_parser("collect", help="collecte d'une source")
    collect.add_argument("--source", required=True, choices=sorted(ADAPTERS))
    collect.add_argument("--limit", type=int, default=0)
    collect.add_argument("--detail", type=int, default=0)
    collect.add_argument("--seasons", type=str, default="")
    collect.add_argument("--dry-run", action="store_true")
    collect.set_defaults(func=cmd_collect)

    conflicts = sub.add_parser("conflicts", help="compare les scores au référentiel principal")
    conflicts.add_argument("--main", default="backend/matchiq.sqlite3")
    conflicts.add_argument("--source", default="football_charts")
    conflicts.set_defaults(func=cmd_conflicts)

    report = sub.add_parser("report", help="écrit un rapport de couverture JSON")
    report.add_argument("--out", default="reports/matchiq_v4/sources_coverage.json")
    report.set_defaults(func=cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
