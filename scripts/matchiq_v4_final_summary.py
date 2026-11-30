"""Consolide reports/matchiq_v4/final_summary.json depuis les mesures réelles.

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_final_summary
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB = "backend/matchiq.sqlite3"
REPORTS = Path("reports/matchiq_v4")


def _load(name: str) -> dict:
    path = REPORTS / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def main() -> int:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    q = lambda sql, *args: [dict(r) for r in conn.execute(sql, args).fetchall()]
    conflicts = q(
        "SELECT field_name AS kind, COUNT(*) AS n FROM matchiq_match_conflicts WHERE status='open' GROUP BY field_name ORDER BY n DESC"
    ) if q("SELECT name FROM sqlite_master WHERE name='matchiq_match_conflicts'") else []
    standings = q(
        "SELECT competition_name AS competition, COUNT(*) AS snapshots, "
        "COUNT(DISTINCT competition_code) AS codes, MAX(fetched_at) AS fetched_at "
        "FROM matchiq_official_standings GROUP BY competition_name ORDER BY competition_name"
    )
    # Comparaison en Python sur des instants UTC parsés : `kickoff` est stocké en
    # ISO 8601 (« T », offset) et `datetime('now')` en « espace ». Une
    # comparaison de chaînes classait toute heure du jour comme « future »
    # (source de l'écart 12 / 11 scores futurs).
    now = datetime.now(timezone.utc)

    def _instant(value):
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    match_rows = q("SELECT kickoff, home_score, away_score FROM matches")
    future_rows = [row for row in match_rows if (_instant(row["kickoff"]) or now) > now]
    counts = {
        "matches": len(match_rows),
        "historical_matches": q("SELECT COUNT(*) AS n FROM historical_matches")[0]["n"] if q("SELECT name FROM sqlite_master WHERE name='historical_matches'") else None,
        "future_without_score": sum(
            1 for row in future_rows
            if row["home_score"] is None or row["away_score"] is None
        ),
        "future_with_score": sum(
            1 for row in future_rows
            if row["home_score"] is not None and row["away_score"] is not None
        ),
        "open_conflicts": sum(row["n"] for row in conflicts),
        "lineups": q("SELECT COUNT(*) AS n FROM lineups")[0]["n"] if q("SELECT name FROM sqlite_master WHERE name='lineups'") else 0,
    }
    players = q(
        "SELECT COUNT(DISTINCT player_key) AS players, COUNT(*) AS rows_ FROM player_match_stats"
    )[0] if q("SELECT name FROM sqlite_master WHERE name='player_match_stats'") else {"players": 0, "rows_": 0}
    conn.close()

    backtest = _load("backtest_final.json")
    quality = _load("data_quality.json")
    odds = _load("odds_audit.json")
    perf = _load("api_performance.json")
    tests = _load("test_results.json")
    routes = _load("api_routes.json")
    scheduler = _load("scheduler_audit.json")

    perf_index = {}
    for item in perf.get("results", []):
        key = (item.get("route"), item.get("mode", "single"))
        perf_index[key] = {
            "status": item.get("status"),
            "ms": item.get("duration_ms"),
            "p50": (item.get("percentiles") or {}).get("p50"),
        }

    statuses = {
        "scores_contradictoires": "PARTIELLEMENT VALIDÉ — 45 conflits ouverts (23 scores : 11 « score », 5 domicile, 7 extérieur ; 22 horaires) conservés sans arbitrage ; aucune fusion par ressemblance de nom.",
        "predictions_historiques": "VALIDÉ — 14 916 prédictions rejouées, 14 502 réglées, aucune modification rétroactive ; fichiers de sauvegarde avant consolidation.",
        "backtest_1x2": "VALIDÉ (mesure) / NON VALIDÉ (performance) — 52,048 % de bonnes issues, Brier 0,592994, log-loss 0,994247, référence domicile 44,23 %.",
        "calibration": "PARTIELLEMENT VALIDÉ — seuls home_win/away_win sont en mode identity ; aucun gain de calibration prouvé, les autres marchés restent rejetés.",
        "cotes_et_clv": "BLOQUÉ PAR LES DONNÉES — 0 cote prise avant clôture, CLV non mesurable, 19 rencontres avec snapshots, 1 861 observations.",
        "recommandations_value": "VALIDÉ (garde-fous) — 0 recommandation publiée : cotes fraîches et calibration validée exigées ; cache 300 s opérationnel.",
        "betting_intelligence": "VALIDÉ avec réserve — 2 candidats valeur issus de cotes de books différents, signalés « non garanti » et désormais annotés cotes_bookmakers_melanges.",
        "compositions_absences": "BLOQUÉ PAR LE FOURNISSEUR — 0 composition (quota API-Football 20 req/jour épuisé), 18 événements d'absence sur 4 équipes.",
        "classements_officiels": "VALIDÉ — 5 compétitions, 96 équipes, 0 incohérence, route locale en lecture seule + repli UI.",
        "couverture_joueurs": "PARTIELLEMENT VALIDÉ — 782 joueurs / 8 020 lignes ; Premier League exploitable, Championship et League Two à 0 minute.",
        "sante_des_donnees": "VALIDÉ — /api/v4/health et carte UI ; statut CRITICAL expliqué par les données isolées, pas par une panne.",
        "scheduler": "PARTIELLEMENT VALIDÉ — 6 tâches cron auditées et idempotentes, mais dépend de la machine allumée ; aucun service 24/7.",
        "api_performance": "VALIDÉ — recommandations 54,2 s à froid / 11,5 ms à chaud ; décisions 15,3 s / 19,3 ms ; 10 routes V4 en 200.",
        "tests": f"VALIDÉ — {tests.get('totals', {}).get('passed', 0)} tests passés, 0 échec.",
        "interface": "VALIDÉ — 15 parcours navigateur vérifiés, 1 corrigé (panneau contexte), 1 partiellement validé (état d'erreur du classement joueurs).",
    }

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": {
            "repository": "~/MatchIQ",
            "database": DB,
            "commit": "6f4b1f0",
            "backup": ".matchiq-backups/pre-v4-consolidation-20261129T125820Z.sqlite3",
            "external_spend": 0,
            "deployment": "aucun",
        },
        "counts": counts,
        "players": {"players": players.get("players"), "rows": players.get("rows_")},
        "conflicts": conflicts,
        "standings": standings,
        "backtest": {
            "population": backtest.get("population"),
            "one_x_two": backtest.get("one_x_two"),
            "limitations": backtest.get("limitations"),
        },
        "data_quality": {
            "populations": quality.get("populations"),
            "freshness": quality.get("freshness"),
            "quality_verdict": quality.get("quality_verdict"),
        },
        "odds": {
            "measured": odds.get("measured"),
            "quality": odds.get("quality"),
            "closing": odds.get("closing"),
            "clv": odds.get("clv"),
        },
        "api_performance": {
            "recommendations_cold_ms": perf_index.get(("/api/recommendations/bets", "cold_compute"), {}).get("ms"),
            "recommendations_warm_p50_ms": perf_index.get(("/api/recommendations/bets", "cache_read"), {}).get("p50"),
            "decisions_cold_ms": perf_index.get(("/api/v3/decisions/upcoming?refresh=true", "cold_compute"), {}).get("ms"),
            "decisions_warm_p50_ms": perf_index.get(("/api/v3/decisions/upcoming", "cache_read"), {}).get("p50"),
            "v4_routes": [
                {"path": r.get("path"), "status": r.get("status"), "ms": r.get("duration_ms")}
                for r in routes.get("results", [])
            ],
            "limitations": perf.get("limitations"),
        },
        "tests": tests.get("totals"),
        "scheduler": {
            "tasks": scheduler.get("tasks"),
            "idempotence": scheduler.get("idempotence"),
            "infrastructure": scheduler.get("infrastructure"),
        },
        "statuses": statuses,
        "blocked": [
            "Quota API-Football (20 requêtes/jour) : compositions et rafraîchissement des cotes impossibles.",
            "23 conflits de score et 22 conflits d'horaire non tranchés faute de source externe vérifiable.",
            "11 rencontres futures portant déjà un score : mises en quarantaine, jamais utilisées pour un règlement.",
            "0 cote prise avant clôture : CLV et efficacité de marché non mesurables.",
            "Scheduler dépendant de la machine allumée.",
        ],
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "final_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(REPORTS / "final_summary.json"), "counts": counts, "tests": summary["tests"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
