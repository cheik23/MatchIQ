"""Audit qualité du staging (phase 2) : lecture seule, rapports et CSV de revue.

Toutes les analyses tournent sur une copie `.tmp/staging_work.sqlite3`.
La base principale n'est ouverte qu'en lecture seule pour le dossier de conflits.
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from backend.app.sources import quality

LIVE_STAGING = Path("backend/matchiq_sources.sqlite3").resolve()


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _counts(conn) -> dict:
    def one(sql: str) -> int:
        return int(conn.execute(sql).fetchone()[0])

    per_source = [dict(r) for r in conn.execute(
        "SELECT source_id, COUNT(*) matches, SUM(home_goals IS NOT NULL) scored,"
        " MIN(kickoff_utc) first_kickoff, MAX(kickoff_utc) last_kickoff,"
        " COUNT(DISTINCT competition_external) competitions, COUNT(DISTINCT country) countries,"
        " COUNT(DISTINCT season) seasons FROM source_matches GROUP BY 1 ORDER BY 1")]
    per_source_events = [dict(r) for r in conn.execute(
        "SELECT source_id, event_type, COUNT(*) n FROM source_match_events GROUP BY 1,2"
        " ORDER BY 1,3 DESC")]
    per_competition = [dict(r) for r in conn.execute(
        "SELECT source_id, competition_external, competition, country, season, COUNT(*) matches,"
        " SUM(home_goals IS NOT NULL) scored, MIN(kickoff_utc) first_kickoff,"
        " MAX(kickoff_utc) last_kickoff FROM source_matches"
        " GROUP BY source_id, competition_external, season ORDER BY matches DESC")]
    return {
        "matches_total": one("SELECT COUNT(*) FROM source_matches"),
        "matches_scored": one("SELECT COUNT(*) FROM source_matches WHERE home_goals IS NOT NULL"),
        "events_total": one("SELECT COUNT(*) FROM source_match_events"),
        "standings_rows": one("SELECT COUNT(*) FROM source_standings"),
        "lineup_rows": one("SELECT COUNT(*) FROM source_lineups"),
        "availability_rows": one("SELECT COUNT(*) FROM source_availability"),
        "odds_quote_rows": one("SELECT COUNT(*) FROM source_odds_quotes"),
        "payload_rows": one("SELECT COUNT(*) FROM source_raw_payloads"),
        "payload_bytes": one("SELECT COALESCE(SUM(bytes),0) FROM source_raw_payloads"),
        "conflict_rows": one("SELECT COUNT(*) FROM source_conflicts"),
        "per_source": per_source,
        "per_source_events": per_source_events,
        "per_competition": per_competition,
        "competitions_total": len({(c["source_id"], c["competition_external"]) for c in per_competition}),
        "football_charts_intact": one(
            "SELECT COUNT(*) FROM source_matches WHERE source_id='football_charts'") == 76989,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging", default=".tmp/staging_work.sqlite3")
    parser.add_argument("--main", default="backend/matchiq.sqlite3")
    parser.add_argument("--out", default="reports/matchiq_v4")
    parser.add_argument("--datasets", default="backend/datasets")
    args = parser.parse_args(argv)

    staging = Path(args.staging)
    if staging.resolve() == LIVE_STAGING:
        raise SystemExit("Refus : travaillez sur une copie du staging, pas sur backend/matchiq_sources.sqlite3.")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    conn = _connect(staging)
    now = datetime.now(timezone.utc).isoformat()
    counts = _counts(conn)

    # 1. dédoublonnage / rapprochement
    matches = quality.load_matches(conn)
    reconciliation = quality.reconcile(matches)
    _write_json(out / "sources_dedup_report.json", {
        "report": "sources_dedup_report",
        "generated_at": now,
        "staging": str(staging),
        "counts": {k: v for k, v in counts.items()
                   if k not in {"per_competition", "per_source_events"}},
        "reconciliation": reconciliation,
        "policy": {
            "identity_criteria": ["équipes normalisées", "horaire UTC (±15 min = certain, ±180 min = probable)",
                                   "date identique", "compétition et saison en contrôle"],
            "score_role": "information secondaire, jamais critère d'identité",
            "merge": "aucune fusion écrite : le rapport est une proposition",
        },
    })

    # 2. événements
    events = quality.event_groups(conn)
    duplicates = quality.duplicate_events_between_sources(conn)
    _write_json(out / "sources_events_audit.json", {
        "report": "sources_events_audit",
        "generated_at": now,
        "totals": {k: v for k, v in events.items() if k != "rows"},
        "cross_source_comparison": duplicates,
    })

    # 3. anomalies de minutes
    _write_json(out / "sources_minute_anomalies.json", {
        "report": "sources_minute_anomalies",
        "generated_at": now,
        **quality.minute_anomalies(conn),
    })

    # 4. conflits de score
    dossier = quality.conflict_dossier(conn, args.main)
    _write_json(out / "sources_conflicts_dossier.json", {
        "report": "sources_conflicts_dossier",
        "generated_at": now,
        "main_database": str(Path(args.main)),
        **dossier,
    })

    # 5. équipes
    catalogue = quality.team_catalogue(conn)
    teams = quality.team_candidates(catalogue)
    _write_json(out / "sources_teams_mapping.json", {
        "report": "sources_teams_mapping",
        "generated_at": now,
        **teams,
    })

    # 6. payloads
    payloads = quality.payload_integrity(conn, args.datasets)
    _write_json(out / "sources_payload_integrity.json", {
        "report": "sources_payload_integrity",
        "generated_at": now,
        **payloads,
    })

    # 7. touchline
    _write_json(out / "sources_touchline_clarification.json", {
        "report": "sources_touchline_clarification",
        "generated_at": now,
        **quality.touchline_breakdown(conn),
    })

    # 8. CSV de revue : liens de matchs
    links_path = out / "sources_match_links.csv"
    with links_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["canonical_key", "kind", "sources", "external_ids", "kickoffs",
                          "competitions", "home_team", "away_team", "scores", "score_consistent",
                          "kickoff_spread_minutes"])
        for group in quality.build_groups(matches):
            classified = quality.classify_group(group)
            if classified["kind"] == "single_source":
                continue
            rows = group["rows"]
            writer.writerow([
                f"{classified['pair'][0]}|{classified['pair'][1]}|"
                f"{min(classified['dates']) if classified['dates'] else ''}",
                classified["kind"],
                "+".join(classified["sources"]),
                ";".join(f"{s}:{e}" for s, e in classified["external_ids"].items()),
                ";".join(str(r["kickoff_utc"]) for r in rows),
                ";".join(f"{r['source_id']}:{r['competition']}" for r in rows),
                rows[0]["home_team"],
                rows[0]["away_team"],
                ";".join(f"{a}-{b}" for a, b in classified["scores"]),
                classified["score_consistent"],
                classified["kickoff_spread_minutes"],
            ])

    # 9. CSV de revue : équipes
    teams_path = out / "sources_team_candidates.csv"
    candidate_index: dict[str, list[str]] = {}
    for entry in teams["exact_examples"]:
        for name in entry["names"]:
            candidate_index.setdefault(name, []).append("exact:" + entry["normalized"])
    for entry in teams["ambiguous_examples"]:
        for name in entry["names"]:
            candidate_index.setdefault(name, []).append("ambiguous:" + entry["reason"])
    for fuzzy in teams["fuzzy_examples"]:
        candidate_index.setdefault(fuzzy["left"], []).append(
            f"fuzzy:{fuzzy['right']}({fuzzy['ratio']},{fuzzy['confidence']})")
    with teams_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["source", "original_name", "normalized", "countries", "competitions",
                          "matches", "female", "reserve", "youth", "candidate", "confidence"])
        for team in sorted(catalogue, key=lambda t: (t["normalized"], t["source_id"])):
            key = f"{team['source_id']}:{team['original_name']}"
            candidates = candidate_index.get(key, [])
            confidence = ("exact" if any(c.startswith("exact:") for c in candidates)
                          else "ambiguous" if any(c.startswith("ambiguous:") for c in candidates)
                          else "fuzzy" if candidates else "none")
            writer.writerow([team["source_id"], team["original_name"], team["normalized"],
                             "|".join(team["countries"]), "|".join(team["competitions"]),
                             team["matches"], team["flags"]["female"], team["flags"]["reserve"],
                             team["flags"]["youth"], "|".join(candidates), confidence])

    # 10. proposition canonique
    _write_json(out / "sources_canonical_proposal.json", {
        "report": "sources_canonical_proposal",
        "generated_at": now,
        "applied": False,
        "match_links_csv": str(links_path),
        "team_candidates_csv": str(teams_path),
        "sql_proposal": "docs/matchiq-v4/migration-proposal-sources.sql",
        "unique_matches_conservative": reconciliation["unique_matches_conservative"],
        "unique_matches_with_probable": reconciliation["unique_matches_with_probable"],
        "confident_groups": reconciliation["confident_groups"],
        "probable_groups": reconciliation["probable_groups"],
        "ambiguous_groups": reconciliation["ambiguous_groups"],
        "team_exact_candidates": teams["exact_cross_source"],
        "team_ambiguous": teams["ambiguous"],
        "review_steps": [
            "valider les groupes 'confident' du CSV de liens",
            "arbitrer manuellement les groupes 'probable' et 'ambiguous'",
            "valider les candidats d'équipes 'exact' puis 'fuzzy'",
            "seulement ensuite remplir canonical_match_id dans le staging",
        ],
    })

    _write_json(out / "sources_phase2_summary.json", {
        "report": "sources_phase2_summary",
        "generated_at": now,
        "staging": str(staging),
        "counts": counts,
        "reconciliation": {k: v for k, v in reconciliation.items() if k != "examples"},
        "events": {k: v for k, v in events.items() if k != "rows"},
        "event_comparison": {k: v for k, v in duplicates.items() if k != "examples"},
        "minutes": quality.minute_anomalies(conn)["buckets"],
        "conflicts": {"total": dossier["conflicts"],
                       "single_hypothesis": dossier["with_single_hypothesis"],
                       "no_evidence": dossier["without_evidence"]},
        "teams": {k: v for k, v in teams.items()
                  if k in {"teams_total", "teams_per_source", "exact_cross_source",
                           "ambiguous", "fuzzy_candidates", "flags"}},
        "touchline": {k: v for k, v in quality.touchline_breakdown(conn).items()
                      if k not in {"per_club", "availability_by_status"}},
        "payloads": {k: v for k, v in payloads.items() if k != "payloads"},
    })
    print(f"rapports écrits dans {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
