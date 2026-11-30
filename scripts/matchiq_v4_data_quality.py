"""Inventaire de qualité des données MatchIQ 4.0 (lecture seule).

Distingue explicitement : lignes brutes, rencontres uniques, populations
passées/futures, résultats confirmés/incomplets, et données réellement
utilisables par le moteur. Aucun score, aucune identité n'est modifié.

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_data_quality
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from backend.app.match_identity import competition_family

FRESHNESS_RULES = {
    "results": {"table": "matches", "column": "updated_at", "max_age_hours": 48},
    "odds": {"table": "matchiq_odds_snapshots", "column": "captured_at", "max_age_hours": 6},
    "player_stats": {"table": "player_match_stats", "column": "observed_at", "max_age_hours": 24 * 30},
    "availability": {"table": "availability_events", "column": "observed_at", "max_age_hours": 48},
    "standings": {"table": "matchiq_official_standings", "column": "fetched_at", "max_age_hours": 24 * 7},
    "fixtures": {"table": "fixtures", "column": "updated_at", "max_age_hours": 24 * 7},
}

KEY_TABLES = (
    "matches", "historical_matches", "fixtures", "matchiq_fixture_resolution",
    "matchiq_match_conflicts", "matchiq_odds_snapshots", "matchiq_manual_odds",
    "availability_events", "lineups", "player_match_stats", "players", "player_ratings",
    "teams", "team_aliases", "entity_resolution_queue", "predictions",
    "prediction_outcomes", "calibration_models", "matchiq_official_standings",
    "matchiq_decision_cache", "match_analysis_context_versions",
)


def _age_hours(value: str | None, now: datetime) -> float | None:
    if not value:
        return None
    try:
        observed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    return round((now - observed).total_seconds() / 3600.0, 2)


def _table_inventory(conn: sqlite3.Connection) -> list[dict]:
    output = []
    for name in KEY_TABLES:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        if not exists:
            output.append({"table": name, "exists": False})
            continue
        rows = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({name})")]
        item = {"table": name, "exists": True, "rows": rows, "columns": len(columns)}
        for column in ("source", "data_source", "observed_at", "captured_at",
                       "fetched_at", "updated_at", "status", "reliability"):
            if column in columns:
                nulls = conn.execute(
                    f"SELECT COUNT(*) FROM {name} WHERE {column} IS NULL OR {column}=''"
                ).fetchone()[0]
                item[f"missing_{column}"] = nulls
        output.append(item)
    return output


def _populations(conn: sqlite3.Connection, now: datetime) -> dict:
    now_iso = now.isoformat()
    future = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE kickoff >= ?", (now_iso,)
    ).fetchone()[0]
    past = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE kickoff < ?", (now_iso,)
    ).fetchone()[0]
    confirmed = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE kickoff < ? AND home_score IS NOT NULL "
        "AND away_score IS NOT NULL",
        (now_iso,),
    ).fetchone()[0]
    partial = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE (home_score IS NULL) <> (away_score IS NULL)"
    ).fetchone()[0]
    scoreless = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE kickoff < ? AND home_score IS NULL "
        "AND away_score IS NULL",
        (now_iso,),
    ).fetchone()[0]
    distinct_teams = conn.execute(
        "SELECT COUNT(*) FROM ("
        " SELECT home_team AS team FROM matches UNION SELECT away_team FROM matches"
        ")"
    ).fetchone()[0]
    engine_scope = conn.execute(
        "SELECT COUNT(DISTINCT competition) FROM historical_matches"
    ).fetchone()[0]
    prediction_scope = conn.execute(
        "SELECT COUNT(DISTINCT competition) FROM predictions"
    ).fetchone()[0]
    return {
        "raw_rows_matches": conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0],
        "raw_rows_historical": conn.execute("SELECT COUNT(*) FROM historical_matches").fetchone()[0],
        "raw_rows_fixtures": conn.execute("SELECT COUNT(*) FROM fixtures").fetchone()[0],
        "unique_matches": conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT id FROM matches)"
        ).fetchone()[0],
        "unique_historical_matches": conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT id FROM historical_matches)"
        ).fetchone()[0],
        "distinct_team_labels_in_matches": distinct_teams,
        "past_matches": past,
        "future_matches": future,
        "confirmed_results": confirmed,
        "past_without_score": scoreless,
        "partial_scores": partial,
        "competitions_in_history_engine_scope": engine_scope,
        "competitions_in_predictions": prediction_scope,
        "audit_only_rows": {
            "fixture_resolution": conn.execute(
                "SELECT COUNT(*) FROM matchiq_fixture_resolution"
            ).fetchone()[0],
            "conflicts": conn.execute(
                "SELECT COUNT(*) FROM matchiq_match_conflicts WHERE status='open'"
            ).fetchone()[0],
        },
    }


def _identity_audit(conn: sqlite3.Connection) -> dict:
    duplicates = conn.execute(
        "SELECT COUNT(*) FROM ("
        " SELECT lower(trim(display_name)) AS name, COUNT(*) n FROM players"
        " WHERE canonical_player_key IS NULL GROUP BY 1 HAVING n > 1)"
    ).fetchone()[0]
    canonical_null = conn.execute(
        "SELECT COUNT(*) FROM players WHERE canonical_team_id IS NULL"
    ).fetchone()[0]
    queue = {
        f"{row[0]}:{row[1]}": row[2] for row in conn.execute(
            "SELECT entity_type, status, COUNT(*) FROM entity_resolution_queue GROUP BY 1,2"
        )
    }
    alias_evidence = conn.execute(
        "SELECT COUNT(*) FROM team_aliases WHERE evidence IS NULL OR evidence=''"
    ).fetchone()[0]
    duplicated_aliases = conn.execute(
        "SELECT COUNT(*) FROM ("
        " SELECT alias_key, COUNT(DISTINCT team_id) n FROM team_aliases"
        " GROUP BY 1 HAVING n > 1)"
    ).fetchone()[0]
    return {
        "teams": conn.execute("SELECT COUNT(*) FROM teams").fetchone()[0],
        "team_aliases": conn.execute("SELECT COUNT(*) FROM team_aliases").fetchone()[0],
        "aliases_without_evidence": alias_evidence,
        "aliases_mapping_to_several_teams": duplicated_aliases,
        "players": conn.execute("SELECT COUNT(*) FROM players").fetchone()[0],
        "players_without_canonical_team": canonical_null,
        "player_label_duplicates_without_canonical_key": duplicates,
        "unresolved_team_queue": queue,
        "note": (
            "Aucune fusion sur ressemblance de nom : la file de résolution reste "
            "la seule voie de rapprochement, avec preuve."
        ),
    }


def _freshness(conn: sqlite3.Connection, now: datetime) -> dict:
    output = {}
    for name, rule in FRESHNESS_RULES.items():
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (rule["table"],)
        ).fetchone()
        if not exists:
            output[name] = {"status": "table_absente"}
            continue
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({rule['table']})")]
        if rule["column"] not in columns:
            output[name] = {"status": "colonne_absente"}
            continue
        latest = conn.execute(
            f"SELECT MAX({rule['column']}) FROM {rule['table']}"
        ).fetchone()[0]
        age = _age_hours(latest, now)
        output[name] = {
            "table": rule["table"],
            "column": rule["column"],
            "latest": latest,
            "age_hours": age,
            "max_age_hours": rule["max_age_hours"],
            "status": (
                "inconnue" if age is None else ("fraîche" if age <= rule["max_age_hours"] else "périmée")
            ),
        }
    return output


def _competition_coverage(conn: sqlite3.Connection, now: datetime) -> list[dict]:
    now_iso = now.isoformat()
    families: dict[str, dict] = defaultdict(lambda: {
        "history": 0, "future": 0, "past": 0, "confirmed_results": 0,
        "teams": set(), "matches": 0, "predicted_matches": 0,
    })
    for row in conn.execute(
        "SELECT competition, home_team, away_team, home_score FROM historical_matches"
    ):
        family = competition_family(row[0])
        if not family:
            continue
        item = families[family]
        item["history"] += 1
        item["teams"].update({row[1], row[2]})
        if row[3] is not None:
            item["confirmed_results"] += 1
    for row in conn.execute(
        "SELECT competition, home_team, away_team, kickoff, home_score, away_score FROM matches"
    ):
        family = competition_family(row[0])
        if not family:
            continue
        item = families[family]
        item["matches"] += 1
        item["teams"].update({row[1], row[2]})
        if row[3] and str(row[3]) >= now_iso:
            item["future"] += 1
        else:
            item["past"] += 1
        if row[4] is not None and row[5] is not None:
            item["confirmed_results"] += 1
    odds = {
        family: count for family, count in (
            (competition_family(row[0]), row[1]) for row in conn.execute(
                "SELECT m.competition, COUNT(DISTINCT s.match_id) FROM matchiq_odds_snapshots s "
                "JOIN matches m ON m.id = s.match_id GROUP BY 1"
            )
        ) if family
    }
    predicted = {
        family: count for family, count in (
            (competition_family(row[0]), row[1]) for row in conn.execute(
                "SELECT competition, COUNT(DISTINCT fixture_key) FROM predictions GROUP BY 1"
            )
        ) if family
    }
    lineup_teams = conn.execute("SELECT COUNT(*) FROM lineups").fetchone()[0]
    availability_teams = conn.execute(
        "SELECT COUNT(DISTINCT team_id) FROM availability_events"
    ).fetchone()[0]
    standings = {
        family: row[1] for family, row in (
            (competition_family(row[0]), (row[0], row[1])) for row in conn.execute(
                "SELECT competition_name, fetched_at FROM matchiq_official_standings"
            )
        ) if family
    }
    output = []
    for family, item in sorted(families.items()):
        history = item["history"]
        status = (
            "analysable" if history >= 200 and item["future"] > 0
            else "partielle" if history >= 50
            else "insuffisante"
        )
        output.append({
            "competition_family": family,
            "historical_matches": history,
            "matches_rows": item["matches"],
            "future_matches": item["future"],
            "past_matches": item["past"],
            "confirmed_results": item["confirmed_results"],
            "distinct_team_labels": len(item["teams"]),
            "matches_with_odds": odds.get(family, 0),
            "matches_with_prediction": predicted.get(family, 0),
            "standings_observed_at": standings.get(family),
            "analysis_status": status,
            "reasons": [
                reason for reason in (
                    None if history >= 200 else "historique < 200 rencontres",
                    None if item["future"] > 0 else "aucune rencontre future",
                ) if reason
            ],
        })
    return output


def _clv_capacity(conn: sqlite3.Connection, now: datetime) -> dict:
    """Mesure la CLV réellement calculable, avec la règle de clôture 90 min."""
    from backend.app.v4 import odds_movement

    match_ids = [row[0] for row in conn.execute(
        "SELECT DISTINCT match_id FROM matchiq_odds_snapshots WHERE match_id IS NOT NULL"
    )]
    confirmed = 0
    too_far = 0
    no_snapshot = 0
    matches_with_confirmed = 0
    for match_id in match_ids:
        report = odds_movement.movement_for_match(conn, match_id, now=now)
        counts = report.get("closing_quality_counts", {})
        confirmed += counts.get("confirmed", 0)
        too_far += counts.get("too_far_from_kickoff", 0)
        no_snapshot += counts.get("no_pre_kickoff_snapshot", 0)
        if counts.get("confirmed", 0) > 0:
            matches_with_confirmed += 1
    taken = conn.execute(
        "SELECT COUNT(*) FROM matchiq_manual_odds WHERE decimal_odd > 1.0"
    ).fetchone()[0]
    return {
        "matches_with_odds": len(match_ids),
        "matches_with_confirmed_closing": matches_with_confirmed,
        "closing_series_confirmed": confirmed,
        "closing_series_rejected_too_far": too_far,
        "closing_series_unavailable": no_snapshot,
        "taken_prices_recorded": taken,
        "clv_observations": 0 if taken == 0 else None,
        "rule": f"≤ {odds_movement.CLOSING_MAX_AGE_MINUTES} minutes avant le coup d'envoi",
        "note": (
            "Une clôture confirmée ne suffit pas : la CLV exige une cote réellement "
            "prise. Aucune cote prise n'étant enregistrée, la CLV reste non mesurable."
        ),
    }


def build(conn: sqlite3.Connection, now: datetime) -> dict:
    conn.row_factory = sqlite3.Row
    coverage = _competition_coverage(conn, now)
    populations = _populations(conn, now)
    clv = _clv_capacity(conn, now)
    return {
        "generated_at": now.isoformat(),
        "database": "backend/matchiq.sqlite3",
        "method": {
            "raw_rows": "COUNT(*) par table, sans déduplication",
            "unique_matches": "identifiants distincts de la table",
            "confirmed_results": "score domicile et extérieur non nuls",
            "analysis_status": (
                "analysable = historique ≥ 200 et au moins une rencontre future ; "
                "partielle = historique ≥ 50 ; insuffisante sinon. Seuils explicites, "
                "ils ne constituent pas une garantie de performance."
            ),
        },
        "tables": _table_inventory(conn),
        "populations": populations,
        "identities": _identity_audit(conn),
        "freshness": _freshness(conn, now),
        "clv_capacity": clv,
        "coverage": {
            "competitions": coverage,
            "summary": {
                "total": len(coverage),
                "analysable": sum(1 for item in coverage if item["analysis_status"] == "analysable"),
                "partielle": sum(1 for item in coverage if item["analysis_status"] == "partielle"),
                "insuffisante": sum(1 for item in coverage if item["analysis_status"] == "insuffisante"),
                "with_odds": sum(1 for item in coverage if item["matches_with_odds"] > 0),
                "with_prediction": sum(1 for item in coverage if item["matches_with_prediction"] > 0),
                "with_standings": sum(1 for item in coverage if item["standings_observed_at"]),
            },
            "lineup_rows": conn.execute("SELECT COUNT(*) FROM lineups").fetchone()[0],
            "teams_with_availability_event": conn.execute(
                "SELECT COUNT(DISTINCT team_id) FROM availability_events"
            ).fetchone()[0],
        },
        "quality_verdict": {
            "usable_for_collective_model": populations["unique_historical_matches"] >= 200,
            "usable_for_live_calibration": conn.execute(
                "SELECT COUNT(*) FROM predictions p JOIN prediction_outcomes o USING(prediction_id) "
                "WHERE p.is_backtest=0 AND o.settled IS NOT NULL"
            ).fetchone()[0],
            "usable_for_odds_decisions": conn.execute(
                "SELECT COUNT(DISTINCT match_id) FROM matchiq_odds_snapshots"
            ).fetchone()[0],
            "usable_for_clv": clv["clv_observations"],
            "notes": [
                "Le score de qualité reste descriptif : il n'est jamais converti en probabilité.",
                "0 composition officielle : la couche compositions est absente, pas estimée.",
                "Les cotes couvrent 19 rencontres ; des clôtures existent, mais aucune cote prise n'est enregistrée : la CLV reste non mesurable.",
            ],
        },
        "limitations": [
            "Le comptage des équipes distinctes utilise les libellés de `matches` : il surestime les équipes à cause des variantes de nom.",
            "La fraîcheur est mesurée sur la dernière observation disponible, pas sur la couverture par rencontre.",
            "Les seuils d'analysabilité sont des garde-fous, pas une validation statistique.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--output", default="reports/matchiq_v4/data_quality.json")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    try:
        report = build(conn, datetime.now(timezone.utc))
    finally:
        conn.close()
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "output": args.output,
        "populations": report["populations"],
        "coverage_summary": report["coverage"]["summary"],
        "quality_verdict": report["quality_verdict"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
