"""Classements locaux calculés depuis historical_matches."""
from datetime import datetime
import re
import sqlite3

from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(tags=["Classements MatchIQ"])

EXPLICIT_SEASON = re.compile(r"(?<!\d)(20\d{2})\s*[/\-]\s*(20\d{2})(?!\d)")


def _connect(request: Request):
    db_path = getattr(request.app.state, "db_path", None)
    if db_path is None:
        raise HTTPException(status_code=500, detail="Chemin SQLite indisponible.")
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _season_for_date(value):
    dt = _date(value)
    if dt is None:
        return None
    start = dt.year if dt.month >= 7 else dt.year - 1
    return f"{start}/{start + 1}"


def _explicit_season(competition):
    matches = list(EXPLICIT_SEASON.finditer(competition or ""))
    if not matches:
        return None
    match = matches[-1]
    return f"{match.group(1)}/{match.group(2)}"


def _read_competition(conn, competition):
    rows = conn.execute(
        """SELECT id, competition, home_team, away_team, kickoff,
                  home_score, away_score, data_source
           FROM historical_matches
           WHERE competition = ?
             AND home_score IS NOT NULL AND away_score IS NOT NULL
           ORDER BY kickoff DESC""",
        (competition,),
    ).fetchall()
    return [dict(row) for row in rows]


def _filter_season(rows, competition, season):
    explicit = _explicit_season(competition)
    if explicit:
        if season != explicit:
            return []
        return rows, "season_embedded_in_competition_label", None

    filtered = [r for r in rows if _season_for_date(r.get("kickoff")) == season]
    warning = (
        "Saison estimée selon une coupure au 1er juillet. "
        "Cette convention ne convient pas nécessairement aux compétitions "
        "à année civile ou à calendrier particulier."
    )
    return filtered, "estimated_july_june", warning


def _season_options(rows, competition):
    explicit = _explicit_season(competition)
    if explicit:
        return [explicit]
    return sorted(
        {s for r in rows if (s := _season_for_date(r.get("kickoff")))},
        reverse=True,
    )


def _calculate(rows, split="overall"):
    teams = {}
    used = 0

    def entry(name):
        if name not in teams:
            teams[name] = {
                "team": name, "played": 0, "wins": 0, "draws": 0,
                "losses": 0, "goals_for": 0, "goals_against": 0,
                "goal_difference": 0, "points": 0,
            }
        return teams[name]

    for row in rows:
        home, away = row.get("home_team"), row.get("away_team")
        hs, aws = row.get("home_score"), row.get("away_score")
        if not home or not away or hs is None or aws is None:
            continue
        used += 1
        if split in ("overall", "home"):
            h = entry(home)
            h["played"] += 1
            h["goals_for"] += hs
            h["goals_against"] += aws
            if hs > aws:
                h["wins"] += 1
                h["points"] += 3
            elif hs == aws:
                h["draws"] += 1
                h["points"] += 1
            else:
                h["losses"] += 1

        if split in ("overall", "away"):
            a = entry(away)
            a["played"] += 1
            a["goals_for"] += aws
            a["goals_against"] += hs
            if aws > hs:
                a["wins"] += 1
                a["points"] += 3
            elif aws == hs:
                a["draws"] += 1
                a["points"] += 1
            else:
                a["losses"] += 1

    for item in teams.values():
        item["goal_difference"] = item["goals_for"] - item["goals_against"]

    ordered = sorted(
        teams.values(),
        key=lambda x: (
            -x["points"], -x["goal_difference"], -x["goals_for"],
            x["team"].casefold(),
        ),
    )
    for index, item in enumerate(ordered, start=1):
        item["rank"] = index
    return ordered, used


def _selected_rows(request, competition, season):
    conn = _connect(request)
    try:
        rows = _read_competition(conn, competition)
    finally:
        conn.close()

    if not rows:
        raise HTTPException(
            status_code=404,
            detail="Aucun résultat historique complet pour cette compétition.",
        )

    filtered = _filter_season(rows, competition, season)
    if isinstance(filtered, tuple) and len(filtered) == 3:
        selected, basis, warning = filtered
    else:
        selected = filtered
        basis, warning = "unknown", None

    if not selected:
        raise HTTPException(
            status_code=404,
            detail="Aucun résultat pour cette saison et cette compétition.",
        )
    return selected, basis, warning


@router.get("/api/rankings/competitions")
def ranking_competitions(request: Request):
    conn = _connect(request)
    try:
        rows = conn.execute(
            """SELECT competition, COUNT(*) AS match_count,
                      COUNT(DISTINCT home_team) + COUNT(DISTINCT away_team)
                          AS team_occurrences,
                      MIN(kickoff) AS first_match,
                      MAX(kickoff) AS last_match
               FROM historical_matches
               WHERE competition IS NOT NULL AND competition != ''
                 AND home_score IS NOT NULL AND away_score IS NOT NULL
               GROUP BY competition
               ORDER BY match_count DESC, competition COLLATE NOCASE"""
        ).fetchall()
        result = []
        for row in rows:
            competition = row["competition"]
            matches = _read_competition(conn, competition)
            teams = {r["home_team"] for r in matches if r["home_team"]}
            teams.update(r["away_team"] for r in matches if r["away_team"])
            result.append({
                "competition": competition,
                "match_count": row["match_count"],
                "team_count": len(teams),
                "first_match": row["first_match"],
                "last_match": row["last_match"],
                "seasons": _season_options(matches, competition),
                "season_basis": (
                    "season_embedded_in_competition_label"
                    if _explicit_season(competition)
                    else "estimated_july_june"
                ),
            })
        return {"items": result, "count": len(result), "source": "historical_matches"}
    finally:
        conn.close()


@router.get("/api/rankings/standings")
def ranking_standings(
    request: Request,
    competition: str = Query(..., min_length=1, max_length=200),
    season: str = Query(..., min_length=4, max_length=20),
    split: str = Query("overall", pattern="^(overall|home|away)$"),
):
    rows, basis, warning = _selected_rows(request, competition, season)
    standings, used = _calculate(rows, split)
    return {
        "competition": competition, "season": season, "split": split,
        "season_basis": basis, "warning": warning,
        "match_count": used, "items": standings,
        "source": "historical_matches",
        "note": "Classement recalculé depuis les scores enregistrés ; les égalités ne sont pas départagées par les confrontations directes.",
    }


@router.get("/api/rankings/team")
def ranking_team(
    request: Request,
    competition: str = Query(..., min_length=1, max_length=200),
    season: str = Query(..., min_length=4, max_length=20),
    team: str = Query(..., min_length=1, max_length=200),
):
    rows, basis, warning = _selected_rows(request, competition, season)
    team_rows = [
        r for r in rows
        if r.get("home_team") == team or r.get("away_team") == team
    ]
    if not team_rows:
        raise HTTPException(status_code=404, detail="Équipe absente de cette saison.")
    standings, _ = _calculate(rows)
    summary = next((x for x in standings if x["team"] == team), None)
    recent = sorted(
        team_rows, key=lambda r: str(r.get("kickoff") or ""), reverse=True
    )[:10]
    recent_matches = []
    for row in recent:
        is_home = row.get("home_team") == team
        scored = row["home_score"] if is_home else row["away_score"]
        conceded = row["away_score"] if is_home else row["home_score"]
        outcome = "V" if scored > conceded else ("N" if scored == conceded else "D")
        recent_matches.append({
            "kickoff": row.get("kickoff"),
            "opponent": row.get("away_team") if is_home else row.get("home_team"),
            "venue": "Domicile" if is_home else "Extérieur",
            "score": f"{row['home_score']}–{row['away_score']}",
            "outcome": outcome,
            "data_source": row.get("data_source"),
        })
    return {
        "competition": competition, "season": season, "team": team,
        "season_basis": basis, "warning": warning,
        "summary": summary, "recent_matches": recent_matches,
        "source": "historical_matches",
    }
