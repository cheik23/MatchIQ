"""Situation actuelle de chaque compétition (MatchIQ 3.0).

Tout est calculé depuis la base locale : aucun appel réseau, aucune valeur
estimée. Les champs qui ne peuvent pas être établis (calendrier incomplet,
classement officiel absent) restent `None` plutôt que d'être devinés.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.match_identity import competition_family
from backend.app.v3.temporal import match_end


def _parse(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def season_label(kickoff: Any) -> str | None:
    parsed = _parse(kickoff)
    if parsed is None:
        return None
    year = parsed.year
    start = year if parsed.month >= 7 else year - 1
    return f"{start}/{str(start + 1)[-2:]}"


def _team_points(rows: list[sqlite3.Row]) -> dict[str, dict[str, int]]:
    table: dict[str, dict[str, int]] = {}
    for row in rows:
        home, away = row["home_team"], row["away_team"]
        hs, aws = int(row["home_score"]), int(row["away_score"])
        for team in (home, away):
            table.setdefault(team, {"played": 0, "points": 0, "goals_for": 0, "goals_against": 0})
        table[home]["played"] += 1
        table[away]["played"] += 1
        table[home]["goals_for"] += hs
        table[home]["goals_against"] += aws
        table[away]["goals_for"] += aws
        table[away]["goals_against"] += hs
        if hs > aws:
            table[home]["points"] += 3
        elif hs < aws:
            table[away]["points"] += 3
        else:
            table[home]["points"] += 1
            table[away]["points"] += 1
    return table


def competition_state(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    days_upcoming: int = 14,
    limit: int = 40,
    min_results: int = 50,
) -> dict[str, Any]:
    """État par famille de compétition : volume, fraîcheur, saison, prochains matchs."""
    now = now or datetime.now(timezone.utc)
    horizon = now + timedelta(days=days_upcoming)

    rows = conn.execute(
        "SELECT competition, home_team, away_team, kickoff, home_score, away_score "
        "FROM historical_matches WHERE home_score IS NOT NULL AND away_score IS NOT NULL "
        "ORDER BY kickoff DESC"
    ).fetchall()
    # Un résultat n'est valide qu'après la fin de la rencontre : les agrégats
    # de saison ne contiennent donc aucune rencontre encore en jeu à `now`.
    results = []
    for row in rows:
        ended = match_end(row["kickoff"])
        if ended is None or ended > now:
            continue
        results.append(row)
    upcoming_rows = conn.execute(
        "SELECT competition, home_team, away_team, kickoff FROM matches "
        "WHERE home_score IS NULL AND away_score IS NULL AND kickoff > ? AND kickoff <= ? "
        "ORDER BY kickoff ASC",
        (now.isoformat(), horizon.isoformat()),
    ).fetchall()

    grouped: dict[str, dict[str, Any]] = {}
    for row in results:
        family = competition_family(row["competition"]) or str(row["competition"] or "inconnue")
        entry = grouped.setdefault(
            family,
            {
                "competition_family": family,
                "results_total": 0,
                "results_last_30d": 0,
                "last_result_at": None,
                "latest_season": None,
                "season_rows": [],
                "goal_total": 0,
                "home_wins": 0,
                "draws": 0,
                "away_wins": 0,
                "teams": set(),
            },
        )
        entry["results_total"] += 1
        parsed = _parse(row["kickoff"])
        if parsed and (now - parsed).days <= 30:
            entry["results_last_30d"] += 1
        if entry["last_result_at"] is None:
            entry["last_result_at"] = row["kickoff"]
            entry["latest_season"] = season_label(row["kickoff"])
        season = season_label(row["kickoff"])
        if season == entry["latest_season"]:
            entry["season_rows"].append(row)
        entry["goal_total"] += int(row["home_score"]) + int(row["away_score"])
        if int(row["home_score"]) > int(row["away_score"]):
            entry["home_wins"] += 1
        elif int(row["home_score"]) == int(row["away_score"]):
            entry["draws"] += 1
        else:
            entry["away_wins"] += 1
        entry["teams"].add(str(row["home_team"]))
        entry["teams"].add(str(row["away_team"]))

    upcoming: dict[str, list[sqlite3.Row]] = {}
    for row in upcoming_rows:
        family = competition_family(row["competition"]) or str(row["competition"] or "inconnue")
        upcoming.setdefault(family, []).append(row)

    competitions = []
    for family, entry in grouped.items():
        rows = entry["season_rows"]
        total = entry["results_total"]
        table = _team_points(rows) if rows else {}
        standings = sorted(
            (
                {
                    "team": team,
                    "played": stats["played"],
                    "points": stats["points"],
                    "goals_for": stats["goals_for"],
                    "goals_against": stats["goals_against"],
                    "points_per_match": round(stats["points"] / stats["played"], 3)
                    if stats["played"]
                    else None,
                }
                for team, stats in table.items()
            ),
            key=lambda item: (-item["points"], -(item["goals_for"] - item["goals_against"])),
        )[:5]
        last = _parse(entry["last_result_at"])
        competitions.append(
            {
                "competition_family": family,
                "season": entry["latest_season"],
                "results_total": total,
                "results_last_30d": entry["results_last_30d"],
                "last_result_at": entry["last_result_at"],
                "days_since_last_result": (now - last).days if last else None,
                "current_season_results": len(rows),
                "teams": len(entry["teams"]),
                "avg_goals_per_match": round(entry["goal_total"] / total, 3) if total else None,
                "home_win_rate": round(entry["home_wins"] / total, 4) if total else None,
                "draw_rate": round(entry["draws"] / total, 4) if total else None,
                "away_win_rate": round(entry["away_wins"] / total, 4) if total else None,
                "standings_top5": standings,
                "upcoming_matches": len(upcoming.get(family, [])),
                "next_match": (
                    {
                        "home_team": upcoming[family][0]["home_team"],
                        "away_team": upcoming[family][0]["away_team"],
                        "kickoff": upcoming[family][0]["kickoff"],
                    }
                    if upcoming.get(family)
                    else None
                ),
                "data_sufficient": total >= 200 and entry["results_last_30d"] > 0,
            }
        )
    competitions.sort(
        key=lambda item: (item["data_sufficient"], item["results_last_30d"], item["results_total"]),
        reverse=True,
    )
    retained = [item for item in competitions if item["results_total"] >= min_results]
    return {
        "generated_at": now.isoformat(),
        "window_days_upcoming": days_upcoming,
        "min_results": min_results,
        "competitions": retained[:limit],
        "total": len(competitions),
        "retained": len(retained),
        "notes": [
            "Volume et classements calculés depuis historical_matches (résultats locaux).",
            "Les compétitions sans résultat récent ont data_sufficient = false.",
        ],
    }
