"""Récupération MatchIQ 3.1 (CLI).

Exemples :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_recover --fetch
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_recover --apply
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_recover --classify --links --settle
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.app.v3.recovery import (
    apply_result_plan,
    backfill_fixture_source_links,
    build_result_plan,
    classify_unscored,
    ensure_recovery_tables,
    fixture_identity,
    link_player_statistics,
    live_predictions_report,
    normalize_result,
    seed_resolution,
)

PARIS = ZoneInfo("Europe/Paris")
SNAPSHOT = Path("reports/matchiq_v3_recovery/results_snapshot.json")


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _backup(path: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = Path(".matchiq-backups") / f"pre-v3.1-{stamp}.sqlite3"
    target.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(path)
    destination = sqlite3.connect(target)
    source.backup(destination)
    integrity = destination.execute("PRAGMA integrity_check").fetchone()[0]
    destination.close()
    source.close()
    if integrity != "ok":
        raise RuntimeError(f"Sauvegarde non intègre : {integrity}")
    return target


def fetch_snapshot(*, start: date | None = None, end: date | None = None) -> dict:
    from backend.app import api_football_provider, espn_provider, football_data_org_provider

    today = datetime.now(PARIS).date()
    end = end or (today - timedelta(days=1))
    start = start or (today - timedelta(days=28))
    if end < start:
        raise ValueError("Fenêtre de récupération invalide.")

    items: list[dict] = []
    sources: dict[str, dict] = {}

    try:
        payload = football_data_org_provider.fetch_matches(start, end)
        rows = payload.get("matches") or []
        items.extend(rows)
        sources["football_data_org"] = {
            "status": "success",
            "rows": len(rows),
            "window": payload.get("window_start"),
            "to": payload.get("window_end"),
        }
    except Exception as exc:
        sources["football_data_org"] = {
            "status": "error", "rows": 0, "error": f"{type(exc).__name__}: {exc}"[:300]
        }

    try:
        payload = espn_provider.fetch_espn_results(start, end)
        rows = payload.get("items") or []
        items.extend(rows)
        sources["espn"] = {
            "status": "success" if rows else "no_data",
            "rows": len(rows),
            "failures": payload.get("failures") or [],
        }
    except Exception as exc:
        sources["espn"] = {
            "status": "error", "rows": 0, "error": f"{type(exc).__name__}: {exc}"[:300]
        }

    api_rows: list[dict] = []
    try:
        used = api_football_provider._today_attempt_count()
        if used >= 15:
            sources["api_football"] = {
                "status": "skipped", "rows": 0,
                "reason": f"plafond local proche ({used}/20 requêtes déjà utilisées)",
            }
        else:
            payload = api_football_provider.fetch_api_football_results(days_back=7)
            api_rows = payload.get("items") or []
            items.extend(api_rows)
            sources["api_football"] = {
                "status": "success" if api_rows else "no_data",
                "rows": len(api_rows),
                "requests_made": payload.get("network_requests_made"),
                "failures": payload.get("failures") or [],
            }
    except Exception as exc:
        sources["api_football"] = {
            "status": "error", "rows": 0, "error": f"{type(exc).__name__}: {exc}"[:300]
        }

    normalized = []
    skipped = 0
    seen: set[tuple[str, str]] = set()
    for row in items:
        result = normalize_result(row)
        if result is None:
            skipped += 1
            continue
        key = (result["source"], result["external_id"])
        if key in seen:
            continue
        seen.add(key)
        normalized.append(result)

    snapshot = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "sources": sources,
        "results": normalized,
        "counts": {
            "raw_rows": len(items),
            "final_results": len(normalized),
            "skipped": skipped,
            "by_source": {
                source: sum(1 for row in normalized if row["source"] == source)
                for source in sorted({row["source"] for row in normalized})
            },
        },
    }
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    (SNAPSHOT.parent / "snapshot.md").write_text(
        "\n".join([
            "# MatchIQ 3.1 — instantané des résultats récupérés",
            "",
            f"Fenêtre : {start.isoformat()} → {end.isoformat()}",
            f"Généré : {snapshot['generated_at']}",
            "",
            "| Source | Statut | Lignes finales |",
            "|---|---|---:|",
            *[
                f"| {name} | {info.get('status')} | {info.get('rows', 0)} |"
                for name, info in sources.items()
            ],
            "",
            f"Total résultats finaux : **{len(normalized)}**",
            f"Lignes brutes : {len(items)} ; ignorées : {skipped}.",
        ]) + "\n",
        encoding="utf-8",
    )
    return snapshot


def _load_snapshot() -> dict:
    if not SNAPSHOT.is_file():
        raise FileNotFoundError(
            f"Instantané absent : {SNAPSHOT}. Lance d'abord --fetch."
        )
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Récupération MatchIQ 3.1")
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--classify", action="store_true")
    parser.add_argument("--links", action="store_true")
    parser.add_argument("--link-fixtures", action="store_true")
    parser.add_argument("--settle", action="store_true")
    parser.add_argument("--start", help="YYYY-MM-DD (fetch)")
    parser.add_argument("--end", help="YYYY-MM-DD (fetch)")
    args = parser.parse_args()

    if args.fetch:
        start = date.fromisoformat(args.start) if args.start else None
        end = date.fromisoformat(args.end) if args.end else None
        snapshot = fetch_snapshot(start=start, end=end)
        print(json.dumps({
            "snapshot": str(SNAPSHOT),
            "window": [snapshot["window_start"], snapshot["window_end"]],
            "counts": snapshot["counts"],
            "sources": snapshot["sources"],
        }, ensure_ascii=False, indent=2))
        return 0

    if args.apply:
        snapshot = _load_snapshot()
        conn = _connect(args.db)
        try:
            ensure_recovery_tables(conn)
            seeded = seed_resolution(conn)
            plan = build_result_plan(conn, snapshot["results"])
            print(json.dumps(plan["summary"], ensure_ascii=False, indent=2))
            backup = _backup(args.db)
            applied = apply_result_plan(conn, plan)
            identities = [
                ident for ident in (
                    fixture_identity(row) for row in snapshot["results"]
                ) if ident is not None
            ]
            classified = classify_unscored(conn, result_identities=identities)
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            print(json.dumps({
                "backup": str(backup),
                "seeded_resolution": seeded,
                "applied": applied,
                "classified": classified,
                "integrity": integrity,
            }, ensure_ascii=False, indent=2))
        finally:
            conn.close()
        return 0

    conn = _connect(args.db)
    try:
        ensure_recovery_tables(conn)
        if args.classify:
            snapshot = _load_snapshot() if SNAPSHOT.is_file() else {"results": []}
            identities = [
                ident for ident in (
                    fixture_identity(row) for row in snapshot.get("results", [])
                ) if ident is not None
            ]
            print(json.dumps(classify_unscored(conn, result_identities=identities),
                             ensure_ascii=False, indent=2))
        if args.link_fixtures:
            print(json.dumps({"fixture_links_inserted": backfill_fixture_source_links(conn)},
                             ensure_ascii=False, indent=2))
        if args.links:
            print(json.dumps(link_player_statistics(conn), ensure_ascii=False, indent=2))
        if args.settle:
            print(json.dumps(live_predictions_report(conn, settle=True),
                             ensure_ascii=False, indent=2))
        if integrity := conn.execute("PRAGMA integrity_check").fetchone()[0]:
            if integrity != "ok":
                print(json.dumps({"integrity": integrity}))
                return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
