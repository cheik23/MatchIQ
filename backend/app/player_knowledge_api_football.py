from __future__ import annotations

"""Quota-aware API-Football player/season collector for MatchIQ.

This router uses the existing API-Football provider limiter and the existing
permanent player-knowledge SQLite schema. It deliberately does not merge
provider identities by name alone.
"""

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.app import api_football_provider
from backend.app.player_knowledge import _connect, _json, _now, _upsert_player, ensure_schema

router = APIRouter(tags=["Player Knowledge · API-Football"])


class APIFootballPlayerSyncRequest(BaseModel):
    league_id: int = Field(ge=1)
    season: int = Field(ge=1990, le=2100)
    max_squads: int = Field(default=2, ge=0, le=4)
    max_player_pages: int = Field(default=1, ge=0, le=3)
    force_refresh: bool = False


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_stamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _state(conn: sqlite3.Connection, job_key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM player_sync_state WHERE source='api_football' AND job_key=?",
        (job_key,),
    ).fetchone()


def _write_state(conn: sqlite3.Connection, job_key: str, details: dict[str, Any]) -> None:
    conn.execute(
        """INSERT INTO player_sync_state(source, job_key, last_success_at, last_status, details_json)
           VALUES ('api_football', ?, ?, 'success', ?)
           ON CONFLICT(source, job_key) DO UPDATE SET
             last_success_at=excluded.last_success_at,
             last_status=excluded.last_status,
             details_json=excluded.details_json""",
        (job_key, _now(), _json(details)),
    )


def _is_recent(conn: sqlite3.Connection, job_key: str, ttl: timedelta, force: bool) -> bool:
    if force:
        return False
    row = _state(conn, job_key)
    if row is None:
        return False
    stamp = _parse_stamp(row["last_success_at"])
    return bool(stamp and (_utc_now() - stamp) < ttl)


def _safe_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _api_player_profile(raw_player: dict[str, Any], stat_entries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    birth = raw_player.get("birth") if isinstance(raw_player.get("birth"), dict) else {}
    position = raw_player.get("position")
    if not position:
        for entry in stat_entries or []:
            games = entry.get("games") if isinstance(entry.get("games"), dict) else {}
            if games.get("position"):
                position = games.get("position")
                break
    return {
        "id": raw_player.get("id"),
        "name": raw_player.get("name"),
        "firstname": raw_player.get("firstname"),
        "lastname": raw_player.get("lastname"),
        "dob": birth.get("date") or raw_player.get("birth_date"),
        "nationality": raw_player.get("nationality"),
        "position": position,
        "height": raw_player.get("height"),
        "weight": raw_player.get("weight"),
        "photo": raw_player.get("photo"),
    }


def _normalise_season_metrics(entries: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    """Normalise API-Football season data while preserving all original fields."""
    additive_paths = {
        "appearances": ("games", "appearences"),
        "lineups": ("games", "lineups"),
        "minutes": ("games", "minutes"),
        "goals": ("goals", "total"),
        "assists": ("goals", "assists"),
        "shots": ("shots", "total"),
        "shots_on_target": ("shots", "on"),
        "passes": ("passes", "total"),
        "passes_key": ("passes", "key"),
        "tackles": ("tackles", "total"),
        "interceptions": ("tackles", "interceptions"),
        "blocks": ("tackles", "blocks"),
        "duels_won": ("duels", "won"),
        "duels_total": ("duels", "total"),
        "dribbles_completed": ("dribbles", "success"),
        "dribbles_attempted": ("dribbles", "attempts"),
        "fouls_drawn": ("fouls", "drawn"),
        "fouls_committed": ("fouls", "committed"),
        "yellow_cards": ("cards", "yellow"),
        "red_cards": ("cards", "red"),
        "yellow_red_cards": ("cards", "yellowred"),
        "saves": ("goals", "saves"),
        "penalties_scored": ("penalty", "scored"),
        "offsides": ("offsides",),
    }
    metrics: dict[str, Any] = {}
    for metric_name, path in additive_paths.items():
        observed: list[int] = []
        for entry in entries:
            current: Any = entry
            for key in path:
                if not isinstance(current, dict):
                    current = None
                    break
                current = current.get(key)
            parsed = _safe_int(current)
            if parsed is not None:
                observed.append(parsed)
        if observed:
            metrics[metric_name] = sum(observed)
    ratings = []
    for entry in entries:
        games = entry.get("games") if isinstance(entry.get("games"), dict) else {}
        rating = _safe_float(games.get("rating"))
        if rating is not None:
            ratings.append(rating)
    if ratings:
        metrics["average_rating"] = round(sum(ratings) / len(ratings), 3)
    accuracies = []
    for entry in entries:
        passes = entry.get("passes") if isinstance(entry.get("passes"), dict) else {}
        accuracy = _safe_float(passes.get("accuracy"))
        if accuracy is not None:
            accuracies.append(accuracy)
    if accuracies:
        metrics["passes_accuracy_values"] = accuracies
    appearances = metrics.get("appearances", 0)
    metrics["raw_statistics"] = entries
    metrics["statistics_completeness"] = "partial" if not entries else "provider_returned"
    return int(appearances or 0), metrics


def _save_current_squad(
    conn: sqlite3.Connection,
    *,
    team_id: int,
    team_name: str,
    players: list[dict[str, Any]],
) -> int:
    stamp = _now()
    prepared: list[tuple[str, dict[str, Any]]] = []
    for item in players:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        profile = _api_player_profile(item)
        player_key = _upsert_player(conn, "api_football", profile, source_label="api-football-current-squad")
        if player_key:
            prepared.append((player_key, item))
    # Only a non-empty provider response is allowed to revise current-membership flags.
    if prepared:
        conn.execute(
            """UPDATE player_team_memberships
               SET is_current_confirmed=0, membership_status='previously_confirmed'
               WHERE source='api_football' AND team_external_id=? AND is_current_confirmed=1""",
            (str(team_id),),
        )
    for player_key, item in prepared:
        conn.execute(
            """INSERT INTO player_team_memberships(
                 source, source_label, team_external_id, team_name, player_key,
                 position, shirt_number, observed_at, raw_json,
                 membership_status, is_current_confirmed
               ) VALUES ('api_football', 'api-football-current-squad', ?, ?, ?, ?, ?, ?, ?, 'current_confirmed', 1)
               ON CONFLICT(source, team_external_id, player_key) DO UPDATE SET
                 team_name=excluded.team_name,
                 position=COALESCE(excluded.position, player_team_memberships.position),
                 shirt_number=COALESCE(excluded.shirt_number, player_team_memberships.shirt_number),
                 observed_at=excluded.observed_at,
                 raw_json=excluded.raw_json,
                 membership_status='current_confirmed',
                 is_current_confirmed=1""",
            (
                str(team_id), team_name, player_key, item.get("position"),
                item.get("number"), stamp, _json(item),
            ),
        )
    return len(prepared)


def _save_season_page(
    conn: sqlite3.Connection,
    *,
    rows: list[dict[str, Any]],
    league_id: int,
    league_name: str,
    season: int,
) -> tuple[int, int]:
    saved_players = 0
    saved_season_rows = 0
    for item in rows:
        if not isinstance(item, dict):
            continue
        raw_player = item.get("player") if isinstance(item.get("player"), dict) else {}
        stat_entries = item.get("statistics") if isinstance(item.get("statistics"), list) else []
        stat_entries = [entry for entry in stat_entries if isinstance(entry, dict)]
        profile = _api_player_profile(raw_player, stat_entries)
        player_key = _upsert_player(
            conn, "api_football", profile, source_label="api-football-season-statistics"
        )
        if not player_key:
            continue
        saved_players += 1
        grouped: dict[tuple[str, int], list[dict[str, Any]]] = {}
        comp_names: dict[str, str] = {}
        for entry in stat_entries:
            league = entry.get("league") if isinstance(entry.get("league"), dict) else {}
            comp_id = str(league.get("id") or league_id)
            comp_season = _safe_int(league.get("season")) or season
            grouped.setdefault((comp_id, comp_season), []).append(entry)
            comp_names[comp_id] = str(league.get("name") or league_name)
        # The endpoint can return a player profile without season statistics.
        # Keep the profile, but do not fabricate an empty season row.
        if not grouped:
            continue
        for (comp_id, comp_season), entries in grouped.items():
            appearances, metrics = _normalise_season_metrics(entries)
            conn.execute(
                """INSERT INTO player_season_stats(
                     player_key, source, competition_id, competition_name, season,
                     appearances, metrics_json, match_count, captured_at, provenance
                   ) VALUES (?, 'api-football', ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(player_key, source, competition_id, season) DO UPDATE SET
                     competition_name=excluded.competition_name,
                     appearances=excluded.appearances,
                     metrics_json=excluded.metrics_json,
                     match_count=excluded.match_count,
                     captured_at=excluded.captured_at,
                     provenance=excluded.provenance""",
                (
                    player_key, comp_id, comp_names.get(comp_id, league_name), comp_season,
                    appearances, _json(metrics), appearances, _now(),
                    "API-Football /players filtré par ligue et saison ; données fournisseur conservées dans raw_statistics.",
                ),
            )
            saved_season_rows += 1
    return saved_players, saved_season_rows


@router.get("/api/players/api-football/leagues")
def search_api_football_leagues(
    search: str | None = Query(default=None, min_length=2, max_length=80),
    league_id: int | None = Query(default=None, alias="id", ge=1),
    country: str | None = Query(default=None, min_length=2, max_length=80),
    season: int | None = Query(default=None, ge=2000, le=2100),
    current: bool | None = Query(default=None),
    league_type: str | None = Query(default=None, alias="type", max_length=20),
):
    """Search or filter league IDs using one quota-controlled API-Football call."""
    if not api_football_provider.is_configured():
        raise HTTPException(status_code=503, detail="Clé API-Football absente.")

    if not any((search, league_id is not None, country, season is not None,
                current is not None, league_type)):
        raise HTTPException(
            status_code=422,
            detail="Indique au moins un filtre : search, id, country, season, current ou type.",
        )

    try:
        items, meta = api_football_provider.search_player_leagues(
            search,
            league_id=league_id,
            country=country,
            season=season,
            current=current,
            league_type=league_type,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Recherche API-Football impossible : {type(exc).__name__}: {str(exc)[:180]}",
        ) from exc

    return {
        "status": "ok",
        "source": "API-Football",
        "filters": meta.get("filters_sent", {}),
        "items": items,
        "quota": meta,
    }


@router.get("/api/players/api-football/status")
def api_football_player_status(request: Request):
    with _connect(request) as conn:
        ensure_schema(conn)
        players = conn.execute(
            "SELECT COUNT(*) FROM players WHERE player_key LIKE 'api_football:%' AND entity_type='player'"
        ).fetchone()[0]
        memberships = conn.execute(
            "SELECT COUNT(*) FROM player_team_memberships WHERE source='api_football' AND is_current_confirmed=1"
        ).fetchone()[0]
        seasons = conn.execute(
            "SELECT COUNT(*) FROM player_season_stats WHERE source='api-football'"
        ).fetchone()[0]
        latest = conn.execute(
            "SELECT MAX(captured_at) FROM player_season_stats WHERE source='api-football'"
        ).fetchone()[0]
    used = api_football_provider._today_attempt_count()
    limit = int(api_football_provider.MAX_NETWORK_REQUESTS_PER_DAY)
    return {
        "status": "ok", "configured": api_football_provider.is_configured(),
        "players": players, "confirmed_current_memberships": memberships,
        "season_stat_rows": seasons, "last_statistics_capture_at": latest,
        "local_requests_used_today": used, "local_daily_limit": limit,
        "local_requests_remaining": max(0, limit - used),
        "note": "Le compteur local partagé avec les calendriers, compositions et blessures est conservé ; les données sont enregistrées dans SQLite.",
    }


@router.post("/api/players/sync/api-football")
def sync_api_football_players(request: Request, body: APIFootballPlayerSyncRequest):
    if not api_football_provider.is_configured():
        raise HTTPException(status_code=503, detail="Clé API-Football absente ou non configurée.")

    run_id = str(uuid.uuid4())
    started = _now()
    stats: dict[str, Any] = {
        "league_id": body.league_id, "season": body.season,
        "teams_found": 0, "squads_fetched": 0, "squad_players_saved": 0,
        "player_pages_fetched": 0, "season_players_saved": 0,
        "season_rows_saved": 0, "api_requests_used": 0,
        "skipped_recent_squads": 0, "skipped_recent_pages": 0, "errors": [],
    }
    attempts_before = api_football_provider._today_attempt_count()

    with _connect(request) as conn:
        ensure_schema(conn)
        conn.execute(
            "INSERT INTO player_sync_runs(run_id, source, started_at, status) VALUES (?, 'api_football', ?, 'running')",
            (run_id, started),
        )
        conn.commit()

    try:
        with _connect(request) as conn:
            ensure_schema(conn)
            teams: list[dict[str, Any]] = []
            team_state_key = f"league_teams:{body.league_id}:{body.season}"
            team_state = _state(conn, team_state_key)
            cached_teams = None
            if team_state and not body.force_refresh:
                stamp = _parse_stamp(team_state["last_success_at"])
                if stamp and (_utc_now() - stamp) < timedelta(days=7):
                    try:
                        cached_teams = json.loads(team_state["details_json"]).get("teams")
                    except (ValueError, TypeError, AttributeError):
                        cached_teams = None
            if isinstance(cached_teams, list):
                teams = [x for x in cached_teams if isinstance(x, dict)]
            elif body.max_squads:
                team_rows, team_meta = api_football_provider.fetch_league_teams(body.league_id, body.season)
                stats["teams_found"] = len(team_rows)
                for row in team_rows:
                    team = row.get("team") if isinstance(row.get("team"), dict) else {}
                    if team.get("id") and team.get("name"):
                        teams.append({"id": int(team["id"]), "name": str(team["name"])})
                _write_state(conn, team_state_key, {"teams": teams, "results": team_meta.get("results")})
                conn.commit()
            stats["teams_found"] = len(teams)

            # Prioritise clubs present in MatchIQ's local calendar.
            local_names: set[str] = set()
            try:
                for row in conn.execute("SELECT home_team, away_team FROM matches"):
                    local_names.update(str(value).strip().casefold() for value in row if value)
            except sqlite3.Error:
                pass
            teams.sort(key=lambda x: (str(x["name"]).casefold() not in local_names, str(x["name"]).casefold()))

            # Player season statistics: one page is one billable API call.
            for page in range(1, body.max_player_pages + 1):
                job_key = f"league_players:{body.league_id}:{body.season}:{page}"
                if _is_recent(conn, job_key, timedelta(hours=24), body.force_refresh):
                    stats["skipped_recent_pages"] += 1
                    continue
                rows, meta = api_football_provider.fetch_league_player_statistics(
                    body.league_id, body.season, page
                )
                stats["player_pages_fetched"] += 1
                discovered_league_name = f"League {body.league_id}"
                if rows and isinstance(rows[0], dict):
                    first_stats = rows[0].get("statistics")
                    if isinstance(first_stats, list) and first_stats and isinstance(first_stats[0], dict):
                        first_league = first_stats[0].get("league")
                        if isinstance(first_league, dict) and first_league.get("name"):
                            discovered_league_name = str(first_league["name"])
                saved_players, saved_rows = _save_season_page(
                    conn, rows=rows, league_id=body.league_id,
                    league_name=discovered_league_name, season=body.season,
                )
                stats["season_players_saved"] += saved_players
                stats["season_rows_saved"] += saved_rows
                _write_state(conn, job_key, {
                    "league_id": body.league_id, "season": body.season,
                    "page": page, "rows_returned": len(rows),
                    "paging": meta.get("paging"),
                    "daily_quota_remaining": meta.get("daily_quota_remaining"),
                })
                conn.commit()
                paging = meta.get("paging") or {}
                total_pages = _safe_int(paging.get("total"))
                if total_pages is not None and page >= total_pages:
                    break

            selected = 0
            for team in teams:
                if selected >= body.max_squads:
                    break
                team_id = int(team["id"])
                job_key = f"squad:{team_id}"
                if _is_recent(conn, job_key, timedelta(days=7), body.force_refresh):
                    stats["skipped_recent_squads"] += 1
                    continue
                squad_rows, squad_meta = api_football_provider.fetch_player_squad(team_id)
                stats["squads_fetched"] += 1
                players_saved = 0
                for squad in squad_rows:
                    squad_team = squad.get("team") if isinstance(squad.get("team"), dict) else {}
                    players = squad.get("players") if isinstance(squad.get("players"), list) else []
                    effective_team_id = int(squad_team.get("id") or team_id)
                    effective_team_name = str(squad_team.get("name") or team["name"])
                    players_saved += _save_current_squad(
                        conn, team_id=effective_team_id, team_name=effective_team_name,
                        players=[p for p in players if isinstance(p, dict)],
                    )
                stats["squad_players_saved"] += players_saved
                _write_state(conn, job_key, {
                    "team_id": team_id, "team_name": team["name"],
                    "players_saved": players_saved, "results": squad_meta.get("results"),
                    "daily_quota_remaining": squad_meta.get("daily_quota_remaining"),
                })
                conn.commit()
                selected += 1

        attempts_after = api_football_provider._today_attempt_count()
        stats["api_requests_used"] = max(0, attempts_after - attempts_before)
        finished = _now()
        status = "success" if not stats["errors"] else "partial"
        with _connect(request) as conn:
            ensure_schema(conn)
            conn.execute(
                """UPDATE player_sync_runs SET finished_at=?, status=?, teams_seen=?, squads_fetched=?,
                   players_seen=?, match_stats_fetched=?, api_requests_used=?, details_json=? WHERE run_id=?""",
                (finished, status, stats["teams_found"], stats["squads_fetched"],
                 stats["season_players_saved"] + stats["squad_players_saved"],
                 stats["player_pages_fetched"], stats["api_requests_used"], _json(stats), run_id),
            )
            conn.commit()
        return {"status": status, "run_id": run_id, **stats,
                "note": "Les effectifs API-Football proviennent de l'endpoint documenté comme effectif courant. Les statistiques sont saisonnières, par ligue et saison. Les identifiants API-Football restent distincts des identifiants KickoffAPI sans rapprochement approximatif."}
    except Exception as exc:
        attempts_after = api_football_provider._today_attempt_count()
        stats["api_requests_used"] = max(0, attempts_after - attempts_before)
        stats["errors"].append(f"{type(exc).__name__}: {str(exc)[:240]}")
        with _connect(request) as conn:
            ensure_schema(conn)
            conn.execute(
                "UPDATE player_sync_runs SET finished_at=?, status='error', api_requests_used=?, details_json=? WHERE run_id=?",
                (_now(), stats["api_requests_used"], _json(stats), run_id),
            )
            conn.commit()
        raise HTTPException(status_code=502, detail={"message": "Synchronisation API-Football interrompue.", "run_id": run_id, "details": stats}) from exc
