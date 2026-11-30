"""Inventaire et diagnostic de couverture des données (P0).

Répond à deux questions factuelles :
1. Que contient réellement la base (volumes, doublons, qualité) ?
2. Pourquoi seuls 2 687 matchs étaient évalués dans le backtest ?
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from backend.app.prediction_engine import _competition_family


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def build_inventory(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, data_source "
        "FROM historical_matches"
    ).fetchall()
    total = len(rows)
    complete = sum(1 for r in rows if r["home_score"] is not None and r["away_score"] is not None)
    incomplete = total - complete

    exact: Counter = Counter()
    potential: dict[tuple, set] = defaultdict(set)
    families: Counter = Counter()
    seasons: Counter = Counter()
    years: Counter = Counter()
    teams: set[str] = set()
    sources: Counter = Counter()
    invalid_dates = 0
    date_only = 0
    null_dates = 0
    null_ids = 0
    invalid_scores = 0

    for row in rows:
        competition = row["competition"]
        family = _competition_family(competition)
        families[family] += 1
        sources[str(row["data_source"] or "unknown")] += 1
        if not row["id"]:
            null_ids += 1
        kickoff_raw = str(row["kickoff"] or "")
        if not kickoff_raw:
            null_dates += 1
        elif len(kickoff_raw) <= 10:
            date_only += 1
        parsed = _parse(kickoff_raw)
        if parsed is None:
            invalid_dates += 1
        else:
            years[str(parsed.year)] += 1
            # Saison européenne : juillet -> juin.
            start_year = parsed.year if parsed.month >= 7 else parsed.year - 1
            seasons[f"{start_year}-{(start_year + 1) % 100:02d}"] += 1
        home_score, away_score = row["home_score"], row["away_score"]
        if home_score is not None and (home_score < 0 or home_score > 15):
            invalid_scores += 1
        if away_score is not None and (away_score < 0 or away_score > 15):
            invalid_scores += 1
        teams.add(str(row["home_team"]))
        teams.add(str(row["away_team"]))
        day = kickoff_raw[:10]
        base = (family, day, str(row["home_team"]).casefold(), str(row["away_team"]).casefold())
        exact[base + (home_score, away_score)] += 1
        potential[base].add((home_score, away_score))

    exact_duplicates = sum(count - 1 for count in exact.values() if count > 1)
    potential_groups = sum(1 for scores in potential.values() if len(scores) > 1)
    conflicting_rows = sum(
        sum(exact[key + score] for score in scores if key + score in exact)
        for key, scores in potential.items()
        if len(scores) > 1
    )

    player_stats = conn.execute("SELECT COUNT(*) FROM player_match_stats").fetchone()[0]
    xg_rows = conn.execute(
        "SELECT COUNT(*) FROM player_match_stats WHERE lower(stats_json) LIKE '%xg%' "
        "OR lower(stats_json) LIKE '%expected_goals%'"
    ).fetchone()[0]

    return {
        "historical_matches_total": total,
        "complete_results": complete,
        "incomplete_results": incomplete,
        "exact_duplicate_rows": exact_duplicates,
        "potential_duplicate_groups": potential_groups,
        "rows_in_conflicting_groups": conflicting_rows,
        "distinct_competition_labels": len({r["competition"] for r in rows}),
        "distinct_competition_families": len(families),
        "families_with_5_matches_or_less": sum(1 for v in families.values() if v <= 5),
        "distinct_seasons": len(seasons),
        "top_families": families.most_common(15),
        "seasons_top": seasons.most_common(10),
        "years": dict(sorted(years.items())),
        "distinct_team_labels": len(teams),
        "sources": dict(sources),
        "player_match_stat_rows": player_stats,
        "player_rows_with_xg": xg_rows,
        "dates": {
            "null": null_dates,
            "date_only": date_only,
            "invalid": invalid_dates,
            "valid_timestamp": total - null_dates - date_only - invalid_dates,
        },
        "ids": {"null": null_ids},
        "invalid_scores": invalid_scores,
    }


def diagnose_backtest_eligibility(
    conn: sqlite3.Connection,
    *,
    start: str | None = None,
    end: str | None = None,
    min_history: int = 20,
) -> dict[str, Any]:
    """Explique, match par match, pourquoi une prédiction serait refusée.

    Reproduit les conditions réelles du moteur : famille de compétition
    identifiable, date valide, historique suffisant AVANT le coup d'envoi.
    """
    from backend.app.v2.team_registry import registry_for

    registry = registry_for(conn)
    rows = conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, data_source "
        "FROM historical_matches ORDER BY kickoff"
    ).fetchall()

    # Index chronologique par famille, pour compter l'historique disponible.
    by_family = defaultdict(list)
    for row in rows:
        parsed = _parse(row["kickoff"])
        if parsed is None:
            continue
        by_family[_competition_family(row["competition"])].append(parsed)
    for values in by_family.values():
        values.sort()

    reasons = Counter()
    eligible = 0
    in_window = 0
    for row in rows:
        family = _competition_family(row["competition"])
        kind = str(row["data_source"] or "")
        if kind in {"openfootball", "openfootball_europe"}:
            source_kind = "historical_dataset"
        elif kind == "api_football":
            source_kind = "api_fixtures"
        elif kind == "espn":
            source_kind = "espn_fixtures"
        else:
            source_kind = "other"

        if not family:
            reasons["competition_not_identified"] += 1
            continue
        if str(row["kickoff"] or "")[:10] < start if start else False:
            continue
        if end and str(row["kickoff"] or "")[:10] > end:
            continue
        in_window += 1
        parsed = _parse(row["kickoff"])
        if parsed is None:
            reasons["invalid_date"] += 1
            continue
        prior = sum(1 for dt in by_family[family] if dt < parsed)
        if prior < min_history:
            reasons["insufficient_history_before_kickoff"] += 1
            continue
        home, away, ok = registry.resolve_pair(
            row["home_team"], row["away_team"], family
        )
        if not ok:
            reasons["team_identity_unresolved"] += 1
            continue
        eligible += 1
        reasons[f"eligible_{source_kind}"] += 1

    return {
        "window": {"start": start, "end": end},
        "rows_in_window": in_window,
        "eligible": eligible,
        "excluded": in_window - eligible,
        "reasons": dict(reasons),
        "min_history": min_history,
    }


def write_reports(conn: sqlite3.Connection, output_dir) -> dict[str, str]:
    from pathlib import Path

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    inventory = build_inventory(conn)
    (directory / "inventory.json").write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    diagnosis = diagnose_backtest_eligibility(conn)
    (directory / "backtest-eligibility.json").write_text(
        json.dumps(diagnosis, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return {
        "inventory": str(directory / "inventory.json"),
        "eligibility": str(directory / "backtest-eligibility.json"),
    }
