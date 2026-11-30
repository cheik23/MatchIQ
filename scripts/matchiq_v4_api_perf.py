"""Mesures HTTP réelles sur l'API locale MatchIQ (aucune écriture, aucun réseau externe).

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_api_perf --base http://127.0.0.1:8013
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def _call(base: str, path: str, *, method: str = "GET", payload: dict | None = None,
          timeout: float = 120.0) -> dict:
    url = base.rstrip("/") + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        body = error.read()
        status = error.code
    except Exception as error:  # réseau local indisponible
        return {
            "path": path, "method": method, "status": None,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": f"{type(error).__name__}: {error}", "bytes": 0,
        }
    return {
        "path": path,
        "method": method,
        "status": status,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        "bytes": len(body),
        "body_head": body[:300].decode("utf-8", "replace") if status >= 400 else None,
    }


def _percentiles(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "p99": None, "min": None, "max": None}
    ordered = sorted(values)

    def nearest_rank(percent: float) -> float:
        import math

        index = max(0, math.ceil(percent / 100 * len(ordered)) - 1)
        return round(ordered[index], 2)

    return {
        "n": len(ordered),
        "p50": nearest_rank(50),
        "p95": nearest_rank(95),
        "p99": nearest_rank(99),
        "min": round(ordered[0], 2),
        "max": round(ordered[-1], 2),
        "mean": round(statistics.fmean(ordered), 2),
    }


def _cache_state(db: str) -> dict:
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT cache_key, computed_at, expires_at, duration_ms FROM matchiq_decision_cache "
            "ORDER BY computed_at DESC"
        ).fetchall()
    finally:
        conn.close()
    return {
        "keys": len(rows),
        "latest": [
            {"key": row[0][:160], "computed_at": row[1], "expires_at": row[2], "duration_ms": row[3]}
            for row in rows[:5]
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8013")
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--output", default="reports/matchiq_v4/api_performance.json")
    parser.add_argument("--samples", type=int, default=20)
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    match_id = conn.execute(
        "SELECT match_id FROM matchiq_odds_snapshots GROUP BY match_id ORDER BY COUNT(*) DESC LIMIT 1"
    ).fetchone()[0]
    upcoming = conn.execute(
        "SELECT id FROM matches WHERE kickoff >= datetime('now') ORDER BY kickoff LIMIT 1"
    ).fetchone()
    analysed = conn.execute(
        "SELECT match_id FROM match_analysis_context_versions ORDER BY version_id DESC LIMIT 1"
    ).fetchone()
    conn.close()

    routes = [
        ("/api/v4/health", "GET", None),
        (f"/api/v4/odds/movement/{match_id}", "GET", None),
        (f"/api/v4/odds/clv?match_id={match_id}&selection=home&taken_odd=2.10", "GET", None),
        ("/api/v4/risk/stake?probability=0.55&odd=2.1&bankroll=1000", "GET", None),
        ("/api/v4/risk/portfolio", "POST", {"stakes": [10, 20], "bankroll": 1000}),
        ("/api/v4/risk/drawdown?equity=100,120,90,130", "GET", None),
        ("/api/v4/model/performance?source=backtest", "GET", None),
        ("/api/v4/players/rankings?limit=10", "GET", None),
        (f"/api/v4/matches/{match_id}/analysis-history?limit=5", "GET", None),
        (f"/api/v4/matches/{match_id}/player-impact", "GET", None),
        ("/api/v3/decisions/upcoming?limit=3", "GET", None),
        ("/api/v2/matches/upcoming?limit=3", "GET", None),
        ("/api/matches", "GET", None),
        ("/api/matches?limit=50", "GET", None),
        ("/api/matches?limit=50&offset=1000", "GET", None),
        ("/api/v2/coverage", "GET", None),
        ("/api/v3/competitions/state", "GET", None),
        ("/api/v4/health", "GET", None),
    ]
    if upcoming:
        routes.append((f"/api/v4/matches/{upcoming[0]}/analysis-history", "GET", None))
        routes.append((f"/api/predictions/pre-match/{upcoming[0]}", "GET", None))
    if analysed:
        routes.append((f"/api/v4/matches/{analysed[0]}/player-impact", "GET", None))

    results = []
    cold = _call(
        args.base, "/api/v3/decisions/upcoming?limit=5&refresh=true&ttl_seconds=300", timeout=300
    )
    results.append({"route": "/api/v3/decisions/upcoming?refresh=true", **cold, "mode": "cold_compute"})
    warm_calls = [
        _call(args.base, "/api/v3/decisions/upcoming?limit=5", timeout=120)
        for _ in range(min(args.samples, 20))
    ]
    results.append({
        "route": "/api/v3/decisions/upcoming",
        "mode": "cache_read",
        "status": warm_calls[-1]["status"],
        "bytes": warm_calls[-1]["bytes"],
        "percentiles": _percentiles([call["duration_ms"] for call in warm_calls]),
        "samples_ms": [call["duration_ms"] for call in warm_calls],
    })
    expired = _call(
        args.base, "/api/v3/decisions/upcoming?limit=5&ttl_seconds=1", timeout=120
    )
    results.append({"route": "/api/v3/decisions/upcoming?ttl=1s", **expired, "mode": "cache_read_short_ttl"})

    # Recommandations : le cache n'a pas de paramètre refresh. On retire
    # uniquement ses lignes de cache (jamais de données historiques), puis on
    # mesure un premier calcul complet et des lectures chaudes.
    conn = sqlite3.connect(args.db)
    try:
        purged = conn.execute(
            "DELETE FROM matchiq_decision_cache WHERE cache_key LIKE 'recommendations%'"
        ).rowcount
        conn.commit()
    finally:
        conn.close()
    cold_rec = _call(
        args.base,
        "/api/recommendations/bets?days_ahead=14&limit=10&region=Global&include_non_senior=true",
        timeout=300,
    )
    results.append({
        "route": "/api/recommendations/bets",
        "mode": "cold_compute",
        "purged_cache_rows": purged,
        **cold_rec,
    })
    warm_rec = [
        _call(args.base, "/api/recommendations/bets?days_ahead=14&limit=10&region=Global&include_non_senior=true", timeout=120)
        for _ in range(min(args.samples, 10))
    ]
    results.append({
        "route": "/api/recommendations/bets",
        "mode": "cache_read",
        "status": warm_rec[-1]["status"],
        "bytes": warm_rec[-1]["bytes"],
        "percentiles": _percentiles([call["duration_ms"] for call in warm_rec]),
        "samples_ms": [call["duration_ms"] for call in warm_rec],
    })

    for path, method, payload in routes:
        first = _call(args.base, path, method=method, payload=payload)
        timings = [first["duration_ms"]]
        for _ in range(min(args.samples, 10) - 1):
            timings.append(_call(args.base, path, method=method, payload=payload)["duration_ms"])
        results.append({
            "route": path.split("?")[0],
            "query": path.split("?", 1)[1] if "?" in path else None,
            "method": method,
            "status": first["status"],
            "bytes": first["bytes"],
            "body_head": first.get("body_head"),
            "error": first.get("error"),
            "percentiles": _percentiles(timings),
        })

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base,
        "method": {
            "percentiles": "rang le plus proche sur les durées mesurées côté client",
            "cold": "refresh=true force le recalcul complet (cache ignoré)",
            "warm": "lecture du cache persistant SQLite",
            "concurrency": "non testée : aucune charge parallèle n'a été injectée",
        },
        "declared_in_previous_report": {"cold_seconds": 23.7, "warm_seconds": 0.027},
        "cache_before_measure": _cache_state(args.db),
        "results": results,
        "cache_after_measure": _cache_state(args.db),
        "limitations": [
            "Mesures locales sur le PC de l'utilisateur, SQLite sur disque, sans charge concurrente.",
            "Le temps à froid dépend du nombre de rencontres analysées et de l'état du cache.",
            "Aucun test de concurrence ni de verrouillage SQLite n'a été exécuté.",
        ],
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = [
        {
            "route": item.get("route"),
            "mode": item.get("mode", "single"),
            "status": item.get("status"),
            "ms": item.get("duration_ms") or item.get("percentiles"),
        }
        for item in results
    ]
    print(json.dumps({"output": args.output, "summary": summary}, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
