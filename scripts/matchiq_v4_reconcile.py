"""Audit de réconciliation 4.0 : classe les trous sans inventer de score.

Usage :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_reconcile
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from backend.app.match_identity import competition_family, normalize_team, parse_datetime


def _score(value):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _gap_explanation(
    conn: sqlite3.Connection, now: datetime, resolution: dict[str, int]
) -> dict:
    """Explique l'écart 1 674 / 1 876 sans forcer les totaux à coïncider.

    Les deux nombres ne mesurent pas la même population :
      1 674 = lignes de `matchiq_fixture_resolution` catégorie `no_result_found` ;
      1 876 = rencontres passées de `matches` sans score, toutes catégories.
    L'écart attendu est donc la somme des autres catégories sans score.
    """
    now_iso = now.isoformat()
    past_without_score = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE kickoff < ? AND (home_score IS NULL OR away_score IS NULL)",
        (now_iso,),
    ).fetchone()[0]
    past_without_score_both_null = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE kickoff < ? AND home_score IS NULL AND away_score IS NULL",
        (now_iso,),
    ).fetchone()[0]
    partial_score = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE kickoff < ? AND (home_score IS NULL) <> (away_score IS NULL)",
        (now_iso,),
    ).fetchone()[0]
    scoreless_categories = [
        name for name in ("no_result_found", "duplicate_fixture", "result_available_in_history")
        if name in resolution
    ]
    explained = sum(resolution[name] for name in scoreless_categories)
    # Rencontres passées sans score mais absentes de la table de résolution :
    # si ce nombre n'est pas nul, l'écart n'est pas entièrement expliqué.
    unclassified = conn.execute(
        "SELECT COUNT(*) FROM matches m WHERE m.kickoff < ? "
        "AND (m.home_score IS NULL OR m.away_score IS NULL) "
        "AND NOT EXISTS (SELECT 1 FROM matchiq_fixture_resolution r WHERE r.match_id=m.id)",
        (now_iso,),
    ).fetchone()[0]
    return {
        "measured_at": now_iso,
        "no_result_found_rows": resolution.get("no_result_found", 0),
        "past_matches_without_score": past_without_score,
        "scoreless_resolution_categories": {
            name: resolution.get(name, 0) for name in scoreless_categories
        },
        "explained_by_resolution": explained,
        "unclassified_past_without_score": unclassified,
        "partial_scores": partial_score,
        "both_scores_missing": past_without_score_both_null,
        "difference_past_minus_no_result": past_without_score - resolution.get("no_result_found", 0),
        "other_scoreless_categories": explained - resolution.get("no_result_found", 0),
        "fully_explained": bool(
            unclassified == 0 and past_without_score == explained
        ),
        "historical_reference": {
            "no_result_found": 1674,
            "matches_past_without_score": 1876,
            "measured_at": "2026-11-29T10:17:09+00:00",
            "source": "reports/matchiq_v4/reconciliation.json (exécution précédente)",
        },
        "finding": (
            "Les deux chiffres du rapport précédent ne portent pas sur la même population : "
            "1 674 ne comptait que la catégorie `no_result_found`, tandis que 1 876 comptait "
            "toutes les rencontres passées sans score de `matches`, toutes catégories confondues. "
            f"À l'instant de référence, la population est de {past_without_score} rencontres, "
            f"réparties en {resolution.get('no_result_found', 0)} `no_result_found`, "
            f"{resolution.get('duplicate_fixture', 0)} `duplicate_fixture` et "
            f"{resolution.get('result_available_in_history', 0)} `result_available_in_history` ; "
            f"{unclassified} rencontre(s) passée(s) sans score n'a/ont pas de ligne de résolution. "
            "Aucun score n'a été inventé pour combler l'écart et aucun total n'a été forcé."
        ),
    }


def _conflicts_crosscheck(
    conn: sqlite3.Connection, duplicate_groups: list[dict]
) -> dict:
    """Vérifie si les groupes contradictoires et les conflits de score sont les mêmes objets."""
    conflicts = [dict(row) for row in conn.execute(
        "SELECT id, match_id, field_name, details_json, status FROM matchiq_match_conflicts "
        "WHERE status='open' AND field_name IN ('home_score','away_score')"
    )]
    contradictory = [group for group in duplicate_groups if group["score_state"] == "conflicting"]
    conflict_match_ids = {str(row["match_id"]) for row in conflicts}

    # Un groupe est « remonté » dès qu'au moins une de ses occurrences porte une
    # ligne de conflit : le conflit est enregistré sur le match maître, pas sur
    # chaque identifiant fournisseur du groupe.
    raised_groups = [
        group for group in contradictory
        if {str(item) for item in group["ids"]} & conflict_match_ids
    ]
    unraised_groups = [
        group for group in contradictory
        if not ({str(item) for item in group["ids"]} & conflict_match_ids)
    ]
    all_group_ids = {str(item) for group in contradictory for item in group["ids"]}
    outside = sorted(conflict_match_ids - all_group_ids)
    return {
        "score_conflict_rows": len(conflicts),
        "fixtures_with_score_conflicts": len(conflict_match_ids),
        "conflicting_duplicate_groups": len(contradictory),
        "conflicting_groups_with_conflict_row": len(raised_groups),
        "same_objects": bool(conflict_match_ids) and not outside and not unraised_groups,
        "fixtures_matching_both": sorted(conflict_match_ids & all_group_ids),
        "score_conflicts_outside_duplicate_groups": outside,
        "contradictory_groups_without_conflict_row": [
            {
                "identity": group["identity"],
                "ids": group["ids"],
                "scores": group["scores"],
            }
            for group in unraised_groups
        ],
        "kickoff_conflicts": {
            row[0]: int(row[1]) for row in conn.execute(
                "SELECT status, COUNT(*) FROM matchiq_match_conflicts "
                "WHERE field_name='kickoff' GROUP BY status"
            )
        },
        "conclusion": (
            "Les conflits de score et les groupes contradictoires décrivent les mêmes "
            "rencontres lorsque les listes `score_conflicts_outside_duplicate_groups` et "
            "`contradictory_groups_without_conflict_row` sont vides. Un même groupe peut "
            "porter deux lignes de conflit (domicile et extérieur) : le nombre de lignes "
            "n'est donc pas comparable directement au nombre de groupes."
        ),
    }


def audit(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    resolution = {
        row[0]: int(row[1]) for row in conn.execute(
            "SELECT category, COUNT(*) FROM matchiq_fixture_resolution GROUP BY category"
        )
    }
    historical = [dict(row) for row in conn.execute(
        "SELECT competition, home_team, away_team, kickoff, home_score, away_score FROM historical_matches"
    )]
    historical_families = {competition_family(row["competition"]) for row in historical}
    historical_families.discard(None)

    no_result = [dict(row) for row in conn.execute(
        "SELECT r.match_id, m.* FROM matchiq_fixture_resolution r "
        "LEFT JOIN matches m ON m.id=r.match_id WHERE r.category='no_result_found'"
    )]
    classes: Counter[str] = Counter()
    samples: dict[str, list[dict]] = defaultdict(list)
    for row in no_result:
        kickoff = parse_datetime(row.get("kickoff"))
        family = competition_family(row.get("competition"))
        if row.get("home_score") is not None and row.get("away_score") is not None:
            category = "resolved_in_matches"
        elif kickoff and kickoff > now:
            category = "future_fixture"
        elif family not in historical_families:
            category = "outside_historical_coverage"
        elif kickoff and (now - kickoff).days > 30:
            category = "covered_competition_but_source_gap"
        else:
            category = "recent_source_gap"
        classes[category] += 1
        if len(samples[category]) < 5:
            samples[category].append({
                "match_id": row.get("match_id"),
                "competition": row.get("competition"),
                "home_team": row.get("home_team"),
                "away_team": row.get("away_team"),
                "kickoff": row.get("kickoff"),
            })

    duplicate_groups = []
    identities: dict[tuple, list[dict]] = defaultdict(list)
    for row in conn.execute("SELECT * FROM matches"):
        item = dict(row)
        kickoff = parse_datetime(item.get("kickoff"))
        family = competition_family(item.get("competition"))
        home = normalize_team(item.get("home_team"), item.get("competition"))
        away = normalize_team(item.get("away_team"), item.get("competition"))
        if not kickoff or not family or not home or not away:
            continue
        identities[(family, kickoff.date().isoformat(), home, away)].append(item)
    for key, items in identities.items():
        if len(items) < 2:
            continue
        raw_scores = {(item.get("home_score"), item.get("away_score")) for item in items}
        known_scores = {
            score for score in raw_scores
            if score[0] is not None and score[1] is not None
        }
        if len(known_scores) > 1:
            score_state = "conflicting"
        elif known_scores and len(known_scores) < len(raw_scores):
            score_state = "partial"
        elif known_scores:
            score_state = "identical"
        else:
            score_state = "no_score"
        duplicate_groups.append({
            "identity": list(key),
            "count": len(items),
            "ids": [item.get("id") for item in items],
            "score_state": score_state,
            "scores": [list(score) for score in sorted(raw_scores, key=str)],
        })

    conflicts = [dict(row) for row in conn.execute(
        "SELECT id, entity_type, match_id, field_name, status, details_json, detected_at "
        "FROM matchiq_match_conflicts WHERE status='open' ORDER BY field_name, id"
    )]
    conflict_counts = Counter(row["field_name"] for row in conflicts)
    fixture_status = {
        row[0]: int(row[1]) for row in conn.execute(
            "SELECT status, COUNT(*) FROM fixtures GROUP BY status"
        )
    }
    scheduled_past = conn.execute(
        "SELECT COUNT(*) FROM fixtures WHERE status='scheduled' AND kickoff_utc < ?",
        (now.isoformat(),),
    ).fetchone()[0]
    gap = _gap_explanation(conn, now, resolution)
    crosscheck = _conflicts_crosscheck(conn, duplicate_groups)
    return {
        "generated_at": now.isoformat(),
        "gap_explanation": gap,
        "conflicts_crosscheck": crosscheck,
        "summary": {
            "historical_matches": len(historical),
            "fixtures": sum(fixture_status.values()),
            "fixture_status": fixture_status,
            "fixtures_scheduled_in_past": scheduled_past,
            "matches": conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0],
            "resolution_categories": resolution,
            "no_result_classified": dict(classes),
            "duplicate_groups": len(duplicate_groups),
            "open_conflicts": len(conflicts),
            "open_conflicts_by_field": dict(conflict_counts),
        },
        "no_result_classification": {
            "counts": dict(classes), "samples": dict(samples),
        },
        "duplicate_groups": duplicate_groups,
        "conflicts": conflicts,
        "conclusion": {
            "scores_invented": 0,
            "duplicates_are_not_all_errors": True,
            "score_conflicts_require_external_proof": conflict_counts.get("home_score", 0) + conflict_counts.get("away_score", 0) > 0,
            "message": (
                "Les doublons identiques sont des observations multi-sources ; "
                "les doublons à scores différents et les 8 conflits de score restent "
                "ouverts tant qu'une source supplémentaire ne tranche pas."
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="backend/matchiq.sqlite3")
    parser.add_argument("--output", default="reports/matchiq_v4/reconciliation.json")
    parser.add_argument(
        "--as-of",
        default=None,
        help="Horodatage UTC de référence (rend le rapport reproductible).",
    )
    args = parser.parse_args()
    if args.as_of:
        observed = parse_datetime(args.as_of)
        if observed is None:
            parser.error("--as-of doit être une date ISO 8601")
        as_of = observed
    else:
        as_of = datetime.now(timezone.utc)
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        report = audit(conn, now=as_of)
    finally:
        conn.close()
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())