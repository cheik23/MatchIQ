from __future__ import annotations

"""Persistent player knowledge store for MatchIQ.

Primary free feed in this first phase: KickoffAPI v2.
- Team squads (Wikidata CC0 where reported by the provider)
- Player statistics attached to completed fixtures

The store is deliberately source-scoped: it never merges players by name alone.
"""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

router = APIRouter(tags=["player-knowledge"])
PARIS = ZoneInfo("Europe/Paris")
SCHEMA_VERSION = 2
MATCHIQ_PLAYER_KNOWLEDGE_QUALITY_FIX_V2 = True


class PlayerSyncRequest(BaseModel):
    lookback_days: int = Field(default=7, ge=1, le=30)
    lookahead_days: int = Field(default=21, ge=1, le=45)
    max_squads: int = Field(default=4, ge=0, le=12)
    max_match_stats: int = Field(default=3, ge=0, le=10)
    force_refresh: bool = False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


@contextmanager
def _connect(request: Request):
    path = Path(request.app.state.db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")')}


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, declaration: str) -> None:
    if column not in _table_columns(conn, table):
        conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {declaration}')


def _migrate_legacy_coach_prefixed_stats(conn: sqlite3.Connection) -> dict:
    """Re-key legacy ch_* stat rows to their explicit native pl_* koId.

    The captured payloads show player.id=ch_* but player.koId=pl_* and a coaches
    photo URL. V2's documented player namespace is pl_*. We trust only that
    explicit provider ID, never the display name.
    """
    migrated = 0
    aliased = 0
    unresolved = 0
    touched: set[tuple[str, str, int]] = set()
    rows = conn.execute(
        """SELECT source, fixture_external_id, player_key, fixture_date,
                  competition_id, competition_name, season, team_name,
                  stats_json, raw_json, captured_at
           FROM player_match_stats
           WHERE source='kickoffapi' AND player_key LIKE 'kickoffapi:ch_%'"""
    ).fetchall()
    for row in rows:
        try:
            raw = json.loads(row["raw_json"] or row["stats_json"] or "{}")
        except (TypeError, ValueError):
            unresolved += 1
            continue
        player = raw.get("player") if isinstance(raw, dict) else None
        if not isinstance(player, dict):
            unresolved += 1
            continue
        canonical_id = str(player.get("koId") or player.get("ko_id") or "").strip()
        if not canonical_id.startswith("pl_"):
            unresolved += 1
            continue
        canonical_player = dict(player)
        canonical_player["id"] = canonical_id
        # Never carry a /coaches/ image over to a player's profile.
        photo = str(canonical_player.get("photo") or canonical_player.get("photo_url") or "")
        if "/coaches/" in photo:
            canonical_player.pop("photo", None)
            canonical_player.pop("photo_url", None)
        canonical_key = _upsert_player(
            conn, "kickoffapi", canonical_player,
            source_label="kickoffapi-v2-player-koid-recovery",
        )
        if not canonical_key:
            unresolved += 1
            continue

        old_key = str(row["player_key"])
        exists = conn.execute(
            """SELECT 1 FROM player_match_stats
               WHERE source=? AND fixture_external_id=? AND player_key=?""",
            (row["source"], row["fixture_external_id"], canonical_key),
        ).fetchone()
        if not exists:
            conn.execute(
                """UPDATE player_match_stats SET player_key=?
                   WHERE source=? AND fixture_external_id=? AND player_key=?""",
                (canonical_key, row["source"], row["fixture_external_id"], old_key),
            )
            migrated += 1
            if row["competition_id"] and row["season"] is not None:
                touched.add((canonical_key, str(row["competition_id"]), int(row["season"])))
        else:
            # Keep both raw observations rather than overwrite one silently.
            unresolved += 1

        conn.execute(
            """UPDATE players SET entity_type='legacy_alias', canonical_player_key=?,
               updated_at=? WHERE player_key=?""",
            (canonical_key, _now(), old_key),
        )
        aliased += 1

    # ch_* rows that cannot be resolved to an explicit pl_* ID must never enter
    # player search or AI contexts. Keep them for audit instead of deleting.
    conn.execute(
        """UPDATE players SET entity_type='legacy_unclassified'
           WHERE player_key LIKE 'kickoffapi:ch_%'
             AND entity_type='player' AND canonical_player_key IS NULL"""
    )
    for player_key, competition_id, season in touched:
        _rebuild_season_totals(conn, player_key, competition_id, season)

    if rows:
        conn.execute(
            """INSERT INTO player_identity_migration_audit(
                 migrated_at, source, legacy_profiles_seen, aliases_created,
                 match_rows_rekeyed, unresolved_rows, details_json
               ) VALUES (?, 'kickoffapi', ?, ?, ?, ?, ?)""",
            (_now(), len(rows), aliased, migrated, unresolved,
             _json({"rule": "player.koId must start with pl_", "legacy_prefix": "ch_"})),
        )
    return {
        "legacy_profiles_seen": len(rows),
        "aliases_created": aliased,
        "match_rows_rekeyed": migrated,
        "unresolved_rows": unresolved,
    }


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create additive player tables. Does not alter or delete existing MatchIQ data."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS matchiq_player_schema (
            version INTEGER PRIMARY KEY,
            installed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS players (
            player_key TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            first_name TEXT,
            last_name TEXT,
            birth_date TEXT,
            nationality TEXT,
            position TEXT,
            height TEXT,
            weight TEXT,
            photo_url TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            entity_type TEXT NOT NULL DEFAULT 'player',
            canonical_player_key TEXT
        );

        CREATE TABLE IF NOT EXISTS player_external_ids (
            source TEXT NOT NULL,
            external_id TEXT NOT NULL,
            player_key TEXT NOT NULL REFERENCES players(player_key) ON DELETE CASCADE,
            source_label TEXT,
            raw_json TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            PRIMARY KEY(source, external_id)
        );
        CREATE INDEX IF NOT EXISTS idx_player_external_ids_key
            ON player_external_ids(player_key);

        CREATE TABLE IF NOT EXISTS player_team_memberships (
            source TEXT NOT NULL,
            source_label TEXT,
            team_external_id TEXT NOT NULL,
            team_name TEXT NOT NULL,
            player_key TEXT NOT NULL REFERENCES players(player_key) ON DELETE CASCADE,
            position TEXT,
            shirt_number TEXT,
            observed_at TEXT NOT NULL,
            raw_json TEXT NOT NULL,
            membership_status TEXT NOT NULL DEFAULT 'unverified_association',
            is_current_confirmed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(source, team_external_id, player_key)
        );
        CREATE INDEX IF NOT EXISTS idx_player_memberships_team
            ON player_team_memberships(team_name);
        CREATE INDEX IF NOT EXISTS idx_player_memberships_player
            ON player_team_memberships(player_key);

        CREATE TABLE IF NOT EXISTS player_match_stats (
            source TEXT NOT NULL,
            fixture_external_id TEXT NOT NULL,
            player_key TEXT NOT NULL REFERENCES players(player_key) ON DELETE CASCADE,
            fixture_date TEXT,
            competition_id TEXT,
            competition_name TEXT,
            season INTEGER,
            team_name TEXT,
            stats_json TEXT NOT NULL,
            raw_json TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            PRIMARY KEY(source, fixture_external_id, player_key)
        );
        CREATE INDEX IF NOT EXISTS idx_player_match_stats_player_date
            ON player_match_stats(player_key, fixture_date DESC);
        CREATE INDEX IF NOT EXISTS idx_player_match_stats_season
            ON player_match_stats(competition_name, season);

        CREATE TABLE IF NOT EXISTS player_season_stats (
            player_key TEXT NOT NULL REFERENCES players(player_key) ON DELETE CASCADE,
            source TEXT NOT NULL,
            competition_id TEXT NOT NULL DEFAULT '',
            competition_name TEXT NOT NULL DEFAULT '',
            season INTEGER NOT NULL,
            appearances INTEGER NOT NULL DEFAULT 0,
            metrics_json TEXT NOT NULL,
            match_count INTEGER NOT NULL DEFAULT 0,
            captured_at TEXT NOT NULL,
            provenance TEXT NOT NULL,
            PRIMARY KEY(player_key, source, competition_id, season)
        );
        CREATE INDEX IF NOT EXISTS idx_player_season_stats_player
            ON player_season_stats(player_key, season DESC);

        CREATE TABLE IF NOT EXISTS player_sync_runs (
            run_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            fixtures_scanned INTEGER NOT NULL DEFAULT 0,
            teams_seen INTEGER NOT NULL DEFAULT 0,
            squads_fetched INTEGER NOT NULL DEFAULT 0,
            players_seen INTEGER NOT NULL DEFAULT 0,
            match_stats_fetched INTEGER NOT NULL DEFAULT 0,
            api_requests_used INTEGER NOT NULL DEFAULT 0,
            details_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS player_sync_state (
            source TEXT NOT NULL,
            job_key TEXT NOT NULL,
            last_success_at TEXT NOT NULL,
            last_status TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(source, job_key)
        );

        CREATE TABLE IF NOT EXISTS player_identity_migration_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            migrated_at TEXT NOT NULL,
            source TEXT NOT NULL,
            legacy_profiles_seen INTEGER NOT NULL,
            aliases_created INTEGER NOT NULL,
            match_rows_rekeyed INTEGER NOT NULL,
            unresolved_rows INTEGER NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}'
        );
        """
    )
    # Additive migrations for databases created by player-knowledge v1.
    _ensure_column(conn, "players", "entity_type", "TEXT NOT NULL DEFAULT 'player'")
    _ensure_column(conn, "players", "canonical_player_key", "TEXT")
    _ensure_column(conn, "player_team_memberships", "membership_status", "TEXT NOT NULL DEFAULT 'unverified_association'")
    _ensure_column(conn, "player_team_memberships", "is_current_confirmed", "INTEGER NOT NULL DEFAULT 0")

    current_version = conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM matchiq_player_schema"
    ).fetchone()[0]
    if int(current_version or 0) < 2:
        _migrate_legacy_coach_prefixed_stats(conn)
        conn.execute(
            "INSERT OR IGNORE INTO matchiq_player_schema(version, installed_at) VALUES (2, ?)",
            (_now(),),
        )
    conn.commit()


def _dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace("%", "")
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _nested_metric(obj: dict, *paths: tuple[str, ...]) -> float | None:
    for path in paths:
        value: Any = obj
        for part in path:
            value = value.get(part) if isinstance(value, dict) else None
        parsed = _number(value)
        if parsed is not None:
            return parsed
    return None


def _season_metrics(rows: list[dict]) -> dict:
    """Aggregate only explicitly supplied numeric match fields; no inferred values."""
    specifications = {
        "goals": (("goals",), ("goals", "total")),
        "assists": (("assists",), ("goals", "assists")),
        "minutes": (("minutes",), ("games", "minutes")),
        "shots": (("shots",), ("shots", "total")),
        "shots_on_target": (("shots_on_target",), ("shots", "on")),
        "passes": (("passes",), ("passes", "total")),
        "tackles": (("tackles",), ("tackles", "total")),
        "yellow_cards": (("yellow_cards",), ("cards", "yellow")),
        "red_cards": (("red_cards",), ("cards", "red")),
        "duels_won": (("duels_won",), ("duels", "won")),
        "duels_total": (("duels_total",), ("duels", "total")),
        "fouls_drawn": (("fouls_drawn",), ("fouls", "drawn")),
        "fouls_committed": (("fouls_committed",), ("fouls", "committed")),
        "interceptions": (("interceptions",), ("tackles", "interceptions")),
        "blocks": (("blocks",), ("tackles", "blocks")),
        "dribbles_completed": (("dribbles_completed",), ("dribbles", "success")),
        "dribbles_attempted": (("dribbles_attempted",), ("dribbles", "attempts")),
        "offsides": (("offsides",),),
        "saves": (("saves",), ("goals", "saves")),
        "penalties_scored": (("penalties_scored",), ("penalty", "scored")),
    }
    totals: dict[str, float] = {}
    supplied: set[str] = set()
    ratings: list[float] = []
    for row in rows:
        raw = row.get("stats") if isinstance(row.get("stats"), dict) else row
        # KickoffAPI fixture-player rows wrap the actual metrics in
        # statistics: [{games, goals, shots, passes, ...}].
        nested = raw.get("statistics") if isinstance(raw, dict) else None
        if isinstance(nested, list):
            first_stats = next((x for x in nested if isinstance(x, dict)), None)
            if first_stats is not None:
                raw = {**first_stats, **{k: v for k, v in raw.items() if k != "statistics"}}
        for metric, paths in specifications.items():
            value = _nested_metric(raw, *paths)
            if value is not None:
                totals[metric] = totals.get(metric, 0.0) + value
                supplied.add(metric)
        rating = _nested_metric(raw, ("rating",), ("games", "rating"))
        if rating is not None:
            ratings.append(rating)
    result: dict[str, Any] = {
        key: (int(value) if value.is_integer() else round(value, 3))
        for key, value in totals.items() if key in supplied
    }
    if ratings:
        result["average_rating"] = round(sum(ratings) / len(ratings), 3)
    result["appearances_with_recorded_stats"] = len(rows)
    return result


def _upsert_player(
    conn: sqlite3.Connection,
    source: str,
    player: dict,
    *,
    source_label: str | None = None,
) -> str | None:
    if not isinstance(player, dict):
        return None
    # KickoffAPI's documented native player namespace is pl_*. Some licensed
    # fixture rows were observed with player.id=ch_* while player.koId=pl_*;
    # use the explicit native player ID and reject non-player coach IDs.
    if source == "kickoffapi":
        candidates = (player.get("koId"), player.get("ko_id"), player.get("id"), player.get("player_id"))
        external_id = next(
            (str(value).strip() for value in candidates
             if value is not None and str(value).strip().startswith("pl_")),
            None,
        )
    else:
        external_id = player.get("id") or player.get("player_id")
    if external_id is None or not str(external_id).strip():
        return None
    external_id = str(external_id).strip()
    player_key = f"{source}:{external_id}"
    name = str(player.get("name") or player.get("display_name") or "").strip()
    first_name = player.get("firstname") or player.get("first_name")
    last_name = player.get("lastname") or player.get("last_name")
    if not name:
        name = " ".join(str(x).strip() for x in (first_name, last_name) if x)
    if not name:
        return None
    stamp = _now()
    photo_url = player.get("photo") or player.get("photo_url")
    if source == "kickoffapi" and "/coaches/" in str(photo_url or ""):
        photo_url = None
    conn.execute(
        """INSERT INTO players(
             player_key, display_name, first_name, last_name, birth_date,
             nationality, position, height, weight, photo_url,
             created_at, updated_at, last_seen_at, entity_type
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'player')
           ON CONFLICT(player_key) DO UPDATE SET
             display_name=CASE
               WHEN length(excluded.display_name) > length(players.display_name)
               THEN excluded.display_name ELSE players.display_name END,
             first_name=COALESCE(excluded.first_name, players.first_name),
             last_name=COALESCE(excluded.last_name, players.last_name),
             birth_date=COALESCE(excluded.birth_date, players.birth_date),
             nationality=COALESCE(excluded.nationality, players.nationality),
             position=COALESCE(excluded.position, players.position),
             height=COALESCE(excluded.height, players.height),
             weight=COALESCE(excluded.weight, players.weight),
             photo_url=COALESCE(excluded.photo_url, players.photo_url),
             updated_at=excluded.updated_at,
             last_seen_at=excluded.last_seen_at""",
        (
            player_key, name, first_name, last_name,
            player.get("dob") or player.get("birth_date"),
            player.get("nationality"), player.get("position"),
            player.get("height"), player.get("weight"),
            photo_url, stamp, stamp, stamp,
        ),
    )
    conn.execute(
        """INSERT INTO player_external_ids(
             source, external_id, player_key, source_label, raw_json, first_seen_at, last_seen_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(source, external_id) DO UPDATE SET
             source_label=COALESCE(excluded.source_label, player_external_ids.source_label),
             raw_json=excluded.raw_json,
             last_seen_at=excluded.last_seen_at""",
        (source, external_id, player_key, source_label, _json(player), stamp, stamp),
    )
    return player_key


def _save_squad(
    conn: sqlite3.Connection,
    *,
    team_id: str,
    team_name: str,
    players: list[dict],
    source_label: str | None,
) -> tuple[int, int]:
    saved = 0
    missing_ids = 0
    stamp = _now()
    for item in players:
        player_key = _upsert_player(conn, "kickoffapi", item, source_label=source_label)
        if not player_key:
            missing_ids += 1
            continue
        conn.execute(
            """INSERT INTO player_team_memberships(
                 source, source_label, team_external_id, team_name, player_key,
                 position, shirt_number, observed_at, raw_json,
                 membership_status, is_current_confirmed
               ) VALUES ('kickoffapi', ?, ?, ?, ?, ?, ?, ?, ?, 'unverified_association', 0)
               ON CONFLICT(source, team_external_id, player_key) DO UPDATE SET
                 source_label=excluded.source_label,
                 team_name=excluded.team_name,
                 position=COALESCE(excluded.position, player_team_memberships.position),
                 shirt_number=COALESCE(excluded.shirt_number, player_team_memberships.shirt_number),
                 observed_at=excluded.observed_at,
                 raw_json=excluded.raw_json,
                 membership_status='unverified_association',
                 is_current_confirmed=0""",
            (
                source_label, str(team_id), team_name, player_key,
                item.get("position"), item.get("number") or item.get("shirt_number"),
                stamp, _json(item),
            ),
        )
        saved += 1
    return saved, missing_ids


def _save_fixture_stats(
    conn: sqlite3.Connection,
    *,
    fixture: dict,
    rows: list[dict],
) -> int:
    fixture_id = str(fixture.get("id") or "")
    if not fixture_id:
        return 0
    league = fixture.get("league") or {}
    fixture_date = fixture.get("date")
    season = league.get("season")
    try:
        season = int(season) if season is not None else (int(str(fixture_date)[:4]) if fixture_date else None)
    except (TypeError, ValueError):
        season = None
    saved = 0
    stamp = _now()
    for item in rows:
        if not isinstance(item, dict):
            continue
        player = item.get("player") if isinstance(item.get("player"), dict) else item
        source_label = "kickoffapi-fixture-player-stats"
        player_key = _upsert_player(conn, "kickoffapi", player, source_label=source_label)
        if not player_key:
            continue
        team = item.get("team") if isinstance(item.get("team"), dict) else {}
        team_name = team.get("name")
        conn.execute(
            """INSERT INTO player_match_stats(
                 source, fixture_external_id, player_key, fixture_date,
                 competition_id, competition_name, season, team_name,
                 stats_json, raw_json, captured_at
               ) VALUES ('kickoffapi', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(source, fixture_external_id, player_key) DO UPDATE SET
                 fixture_date=excluded.fixture_date,
                 competition_id=excluded.competition_id,
                 competition_name=excluded.competition_name,
                 season=excluded.season,
                 team_name=COALESCE(excluded.team_name, player_match_stats.team_name),
                 stats_json=excluded.stats_json,
                 raw_json=excluded.raw_json,
                 captured_at=excluded.captured_at""",
            (
                fixture_id, player_key, fixture_date,
                str(league.get("id") or ""), str(league.get("name") or ""),
                season, team_name, _json(item), _json(item), stamp,
            ),
        )
        saved += 1
    # Rebuild season aggregates only for players touched by this fixture.
    touched = conn.execute(
        "SELECT player_key FROM player_match_stats WHERE source='kickoffapi' AND fixture_external_id=?",
        (fixture_id,),
    ).fetchall()
    for row in touched:
        _rebuild_season_totals(conn, row["player_key"], str(league.get("id") or ""), season)
    return saved


def _rebuild_season_totals(
    conn: sqlite3.Connection, player_key: str, competition_id: str, season: int | None
) -> None:
    if season is None:
        return
    records = conn.execute(
        """SELECT s.competition_name, s.stats_json
           FROM player_match_stats s
           JOIN players p ON p.player_key=s.player_key AND p.entity_type='player'
           WHERE s.source='kickoffapi' AND s.player_key=? AND s.competition_id=? AND s.season=?""",
        (player_key, competition_id, season),
    ).fetchall()
    raw_rows = []
    competition_name = ""
    for record in records:
        try:
            raw = json.loads(record["stats_json"])
        except (TypeError, ValueError):
            continue
        raw_rows.append({"stats": raw})
        competition_name = record["competition_name"] or competition_name
    metrics = _season_metrics(raw_rows)
    stamp = _now()
    conn.execute(
        """INSERT INTO player_season_stats(
             player_key, source, competition_id, competition_name, season,
             appearances, metrics_json, match_count, captured_at, provenance
           ) VALUES (?, 'kickoffapi-derived', ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(player_key, source, competition_id, season) DO UPDATE SET
             competition_name=excluded.competition_name,
             appearances=excluded.appearances,
             metrics_json=excluded.metrics_json,
             match_count=excluded.match_count,
             captured_at=excluded.captured_at,
             provenance=excluded.provenance""",
        (
            player_key, competition_id or "", competition_name, season,
            len(records), _json(metrics), len(records), stamp,
            "Somme des statistiques individuelles des rencontres KickoffAPI enregistrées ; champs absents exclus.",
        ),
    )


def _state(conn: sqlite3.Connection, job_key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM player_sync_state WHERE source='kickoffapi' AND job_key=?",
        (job_key,),
    ).fetchone()


def _fixture_stats_recently_checked(
    conn: sqlite3.Connection,
    fixture_id: str,
    *,
    cooldown_days: int = 7,
    now: datetime | None = None,
) -> bool:
    """Évite de redemander les statistiques récemment absentes."""
    state = _state(conn, f"fixture_stats:{fixture_id}")

    if not state or state["last_status"] != "success":
        return False

    try:
        details = json.loads(state["details_json"] or "{}")
        if not isinstance(details, dict):
            return False

        rows_saved = details.get("rows_saved")
        if rows_saved is None:
            # Compatibilité avec les états enregistrés avant ce correctif.
            no_rows_saved = int(details.get("rows_returned", 0) or 0) <= 0
        else:
            no_rows_saved = int(rows_saved or 0) <= 0

        if not no_rows_saved:
            return False

        checked_at = datetime.fromisoformat(
            str(state["last_success_at"]).replace("Z", "+00:00")
        )
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=timezone.utc)

        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)

        return current - checked_at < timedelta(days=cooldown_days)

    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _write_state(conn: sqlite3.Connection, job_key: str, details: dict) -> None:
    conn.execute(
        """INSERT INTO player_sync_state(source, job_key, last_success_at, last_status, details_json)
           VALUES ('kickoffapi', ?, ?, 'success', ?)
           ON CONFLICT(source, job_key) DO UPDATE SET
             last_success_at=excluded.last_success_at,
             last_status=excluded.last_status,
             details_json=excluded.details_json""",
        (job_key, _now(), _json(details)),
    )


def _fetch_team_squad(team_id: str) -> tuple[list[dict], dict]:
    from backend.app import kickoffapi_provider

    payload, meta = kickoffapi_provider.request(
        f"teams/{quote(str(team_id), safe='')}/squad", {"limit": 2000}
    )
    data = payload.get("data")
    if not isinstance(data, list):
        raise kickoffapi_provider.KickoffAPIError("Réponse /teams/{id}/squad sans liste data.")
    api_meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    return [x for x in data if isinstance(x, dict)], {**meta, "api_meta": api_meta}


def _fixture_status(fixture: dict) -> str:
    status = fixture.get("status")
    if isinstance(status, dict):
        return str(status.get("short") or status.get("long") or "").upper()
    return str(status or "").upper()


@router.get("/api/players/summary")
def players_summary(request: Request):
    with _connect(request) as conn:
        ensure_schema(conn)
        players = conn.execute("SELECT COUNT(*) FROM players WHERE entity_type='player'").fetchone()[0]
        memberships = conn.execute(
            """SELECT COUNT(*) FROM player_team_memberships m
               JOIN players p ON p.player_key=m.player_key WHERE p.entity_type='player'"""
        ).fetchone()[0]
        match_rows = conn.execute(
            """SELECT COUNT(*) FROM player_match_stats s
               JOIN players p ON p.player_key=s.player_key WHERE p.entity_type='player'"""
        ).fetchone()[0]
        seasons = conn.execute(
            """SELECT COUNT(*) FROM player_season_stats s
               JOIN players p ON p.player_key=s.player_key WHERE p.entity_type='player'"""
        ).fetchone()[0]
        latest = conn.execute("SELECT MAX(last_seen_at) FROM players WHERE entity_type='player'").fetchone()[0]
        latest_stats = conn.execute(
            """SELECT MAX(s.captured_at) FROM player_match_stats s
               JOIN players p ON p.player_key=s.player_key WHERE p.entity_type='player'"""
        ).fetchone()[0]
        unverified_memberships = conn.execute(
            """SELECT COUNT(*) FROM player_team_memberships m
               JOIN players p ON p.player_key=m.player_key
               WHERE p.entity_type='player' AND m.is_current_confirmed=0"""
        ).fetchone()[0]
        legacy_aliases = conn.execute("SELECT COUNT(*) FROM players WHERE entity_type LIKE 'legacy_%'").fetchone()[0]
        last_run = conn.execute(
            "SELECT * FROM player_sync_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        return {
            "status": "ok",
            "storage": "sqlite_local_permanent",
            "players": players,
            "team_memberships": memberships,
            "match_stat_rows": match_rows,
            "season_stat_rows": seasons,
            "unverified_team_memberships": unverified_memberships,
            "legacy_profiles_excluded": legacy_aliases,
            "last_player_observation_at": latest,
            "last_statistics_capture_at": latest_stats,
            "last_sync": _dict(last_run),
            "note": "Les identifiants restent séparés par fournisseur ; aucun rapprochement automatique sur le seul nom. Les appartenances issues des listes de clubs sont des associations observées, pas une preuve d'effectif actuel.",
        }


@router.get("/api/players")
def list_players(
    request: Request,
    q: str | None = Query(default=None, max_length=100),
    team: str | None = Query(default=None, max_length=100),
    position: str | None = Query(default=None, max_length=60),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    with _connect(request) as conn:
        ensure_schema(conn)
        clauses: list[str] = []
        params: list[Any] = []
        if q:
            clauses.append("(p.display_name LIKE ? OR p.nationality LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%"])
        if position:
            clauses.append("p.position LIKE ?")
            params.append(f"%{position}%")
        if team:
            clauses.append(
                "EXISTS (SELECT 1 FROM player_team_memberships mt WHERE mt.player_key=p.player_key AND mt.team_name LIKE ?)"
            )
            params.append(f"%{team}%")
        clauses.insert(0, "p.entity_type='player'")
        where = " WHERE " + " AND ".join(clauses)
        total = conn.execute("SELECT COUNT(*) FROM players p" + where, params).fetchone()[0]
        rows = conn.execute(
            """SELECT p.*,
                 (SELECT GROUP_CONCAT(DISTINCT mt.team_name) FROM player_team_memberships mt WHERE mt.player_key=p.player_key) AS teams,
                 (SELECT COUNT(*) FROM player_match_stats st WHERE st.player_key=p.player_key) AS recorded_matches,
                 (SELECT MAX(st.captured_at) FROM player_match_stats st WHERE st.player_key=p.player_key) AS latest_stats_at,
                 (SELECT MAX(mt.membership_status) FROM player_team_memberships mt WHERE mt.player_key=p.player_key) AS membership_status
               FROM players p""" + where + " ORDER BY p.display_name COLLATE NOCASE LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        items = [dict(row) for row in rows]
        return {"status": "ok", "total": total, "limit": limit, "offset": offset, "items": items}


@router.get("/api/players/context")
def players_context(request: Request, names: str = Query(min_length=1, max_length=1000), limit: int = Query(default=12, ge=1, le=30)):
    """Compact read-only context endpoint intended for MatchIQ AI modules."""
    requested = [part.strip() for part in names.split(",") if part.strip()][:20]
    if not requested:
        raise HTTPException(status_code=422, detail="Au moins un nom de joueur est requis.")
    with _connect(request) as conn:
        ensure_schema(conn)
        found: list[dict] = []
        for name in requested:
            rows = conn.execute(
                """SELECT p.player_key, p.display_name, p.position, p.nationality,
                          p.birth_date, p.last_seen_at,
                          (SELECT GROUP_CONCAT(DISTINCT m.team_name) FROM player_team_memberships m WHERE m.player_key=p.player_key) AS teams
                   FROM players p WHERE p.entity_type='player' AND p.display_name LIKE ? ORDER BY p.last_seen_at DESC LIMIT 3""",
                (f"%{name}%",),
            ).fetchall()
            for row in rows:
                item = dict(row)
                stats = conn.execute(
                    """SELECT competition_name, season, metrics_json, captured_at
                       FROM player_season_stats WHERE player_key=?
                       ORDER BY season DESC, captured_at DESC LIMIT 5""",
                    (item["player_key"],),
                ).fetchall()
                item["season_statistics"] = [dict(x) for x in stats]
                membership_rows = conn.execute(
                    """SELECT team_name, source_label, observed_at, membership_status,
                              is_current_confirmed
                       FROM player_team_memberships WHERE player_key=?
                       ORDER BY observed_at DESC LIMIT 10""",
                    (item["player_key"],),
                ).fetchall()
                item["team_memberships"] = [dict(x) for x in membership_rows]
                found.append(item)
        return {
            "status": "ok", "requested_names": requested,
            "items": found[:limit],
            "warning": "Une absence de résultat ne prouve pas que le joueur n'existe pas. Les appartenances de club sont non confirmées comme effectif actuel tant qu'une source ne fournit pas de période valide ou un statut explicite.",
        }


@router.get("/api/players/quality")
def player_data_quality(request: Request):
    """Data-quality counters; never presents unverified club links as current squads."""
    with _connect(request) as conn:
        ensure_schema(conn)
        def count(sql: str) -> int:
            return int(conn.execute(sql).fetchone()[0])
        return {
            "status": "ok",
            "canonical_players": count("SELECT COUNT(*) FROM players WHERE entity_type='player'"),
            "legacy_alias_profiles": count("SELECT COUNT(*) FROM players WHERE entity_type='legacy_alias'"),
            "unclassified_legacy_profiles": count("SELECT COUNT(*) FROM players WHERE entity_type='legacy_unclassified'"),
            "unverified_club_associations": count("""SELECT COUNT(*) FROM player_team_memberships m
                JOIN players p ON p.player_key=m.player_key WHERE p.entity_type='player'
                  AND m.is_current_confirmed=0"""),
            "confirmed_current_memberships": count("""SELECT COUNT(*) FROM player_team_memberships m
                JOIN players p ON p.player_key=m.player_key WHERE p.entity_type='player'
                  AND m.is_current_confirmed=1"""),
            "canonical_match_stat_rows": count("""SELECT COUNT(*) FROM player_match_stats s
                JOIN players p ON p.player_key=s.player_key WHERE p.entity_type='player'"""),
            "legacy_match_stat_rows": count("""SELECT COUNT(*) FROM player_match_stats s
                JOIN players p ON p.player_key=s.player_key WHERE p.entity_type<>'player'"""),
            "note": "Les liens de club actuels ne sont confirmés que si une source fournit explicitement une validité temporelle ou un statut courant. Les alias historiques restent conservés mais exclus des recherches IA.",
        }


@router.get("/api/players/sync/status")
def player_sync_status(request: Request):
    with _connect(request) as conn:
        ensure_schema(conn)
        runs = conn.execute(
            "SELECT * FROM player_sync_runs ORDER BY started_at DESC LIMIT 10"
        ).fetchall()
        states = conn.execute(
            "SELECT * FROM player_sync_state ORDER BY last_success_at DESC LIMIT 100"
        ).fetchall()
        return {
            "status": "ok", "runs": [dict(x) for x in runs],
            "team_states": [dict(x) for x in states],
        }


@router.get("/api/players/{player_key}")
def player_detail(request: Request, player_key: str):
    with _connect(request) as conn:
        ensure_schema(conn)
        player = conn.execute("SELECT * FROM players WHERE player_key=? AND entity_type='player'", (player_key,)).fetchone()
        if player is None:
            raise HTTPException(status_code=404, detail="Joueur absent de la base locale.")
        memberships = conn.execute(
            "SELECT * FROM player_team_memberships WHERE player_key=? ORDER BY observed_at DESC",
            (player_key,),
        ).fetchall()
        seasons = conn.execute(
            "SELECT * FROM player_season_stats WHERE player_key=? ORDER BY season DESC, competition_name",
            (player_key,),
        ).fetchall()
        matches = conn.execute(
            "SELECT * FROM player_match_stats WHERE player_key=? ORDER BY fixture_date DESC LIMIT 50",
            (player_key,),
        ).fetchall()
        def decode(rows, fields):
            output = []
            for row in rows:
                item = dict(row)
                for field in fields:
                    try:
                        item[field.replace("_json", "")] = json.loads(item.pop(field))
                    except (TypeError, ValueError):
                        item[field.replace("_json", "")] = None
                output.append(item)
            return output
        return {
            "status": "ok", "player": dict(player),
            "team_memberships": decode(memberships, ["raw_json"]),
            "season_statistics": decode(seasons, ["metrics_json"]),
            "match_statistics": decode(matches, ["stats_json", "raw_json"]),
        }


@router.post("/api/players/sync")
def sync_players(request: Request, body: PlayerSyncRequest | None = None):
    """Incremental, quota-aware collection from the free KickoffAPI v2 endpoints."""
    from backend.app import kickoffapi_provider

    body = body or PlayerSyncRequest()
    if not kickoffapi_provider.is_configured():
        raise HTTPException(status_code=503, detail="KickoffAPI n'est pas configurée côté serveur.")

    today = datetime.now(PARIS).date()
    date_from = (today - timedelta(days=body.lookback_days)).isoformat()
    date_to = (today + timedelta(days=body.lookahead_days)).isoformat()
    run_id = str(uuid.uuid4())
    started = _now()

    with _connect(request) as conn:
        ensure_schema(conn)
        conn.execute(
            "INSERT INTO player_sync_runs(run_id, source, started_at, status) VALUES (?, 'kickoffapi', ?, 'running')",
            (run_id, started),
        )
        conn.commit()

    stats = {
        "date_from": date_from, "date_to": date_to,
        "fixtures_scanned": 0, "teams_seen": 0, "squads_fetched": 0,
        "fixture_pages_fetched": 0,
        "fixtures_pagination_complete": True,
        "quota_limited": False,
        "stop_api_requests": False,
        "skipped_recent_empty_stats": 0,
        "players_seen": 0, "players_saved": 0, "players_missing_id": 0,
        "match_stats_fetched": 0, "match_stat_rows_saved": 0,
        "api_requests_used": 0, "errors": [], "skipped_recent_teams": 0,
    }

    try:
        fixtures, fixture_meta = kickoffapi_provider.fetch_fixtures(
            date_from, date_to, paginate=True, max_pages=20
        )

        stats["api_requests_used"] += int(
            fixture_meta.get("api_requests_used", 1) or 0
        )
        stats["fixture_pages_fetched"] = int(
            fixture_meta.get("pages_fetched", 1) or 0
        )
        stats["fixtures_pagination_complete"] = bool(
            fixture_meta.get("pagination_complete", True)
        )
        stats["quota_limited"] = bool(
            fixture_meta.get("quota_limited", False)
        )
        stats["stop_api_requests"] = stats["quota_limited"]

        if fixture_meta.get("pagination_error"):
            stats["pagination_error"] = fixture_meta["pagination_error"]

        stats["fixtures_scanned"] = len(fixtures)
        stats["fixtures_source"] = (
            fixture_meta.get("api_meta") or {}
        ).get("source")

        teams: dict[str, str] = {}
        for fixture in fixtures:
            for side in ("home", "away"):
                team = fixture.get(side) if isinstance(fixture.get(side), dict) else {}
                team_id, team_name = team.get("id"), team.get("name")
                if team_id and team_name:
                    teams.setdefault(str(team_id), str(team_name))
        stats["teams_seen"] = len(teams)

        # Prefer clubs appearing in the local calendar where names match exactly.
        with _connect(request) as conn:
            ensure_schema(conn)
            local_names = set()
            try:
                for row in conn.execute("SELECT home_team, away_team FROM matches"):
                    local_names.update(str(v).strip().casefold() for v in row if v)
            except sqlite3.Error:
                pass

            selected_teams = sorted(
                teams.items(), key=lambda item: (item[1].casefold() not in local_names, item[1].casefold())
            )
            selected_count = 0
            for team_id, team_name in selected_teams:
                if stats["stop_api_requests"]:
                    break
                if selected_count >= body.max_squads:
                    break
                state = _state(conn, f"squad:{team_id}")
                if state and not body.force_refresh:
                    try:
                        age = datetime.now(timezone.utc) - datetime.fromisoformat(state["last_success_at"])
                        if age < timedelta(days=7):
                            stats["skipped_recent_teams"] += 1
                            continue
                    except (TypeError, ValueError):
                        pass
                try:
                    squad_rows, squad_meta = _fetch_team_squad(team_id)
                    stats["api_requests_used"] += 1
                    stats["squads_fetched"] += 1
                    stats["players_seen"] += len(squad_rows)
                    source_label = str((squad_meta.get("api_meta") or {}).get("source") or "kickoffapi-v2")
                    saved, missing = _save_squad(
                        conn, team_id=team_id, team_name=team_name,
                        players=squad_rows, source_label=source_label,
                    )
                    stats["players_saved"] += saved
                    stats["players_missing_id"] += missing
                    _write_state(conn, f"squad:{team_id}", {
                        "team_name": team_name, "players_returned": len(squad_rows),
                        "players_saved": saved, "source_label": source_label,
                    })
                    selected_count += 1
                    conn.commit()
                except Exception as exc:
                    stats["errors"].append(f"Effectif {team_name}: {type(exc).__name__}: {str(exc)[:220]}")
                    # Do not continue hammering a source after a quota wall or authentication failure.
                    code = getattr(exc, "code", None)
                    status_code = getattr(exc, "status_code", None)
                    if status_code in (401, 403, 429) or code:
                        stats["stop_api_requests"] = True
                        break

            # Match-level statistics are immutable once the fixture is completed.
            completed = [
                fx for fx in fixtures
                if _fixture_status(fx) in {"FT", "AET", "PEN"}
            ]
            completed.sort(key=lambda fx: str(fx.get("date") or ""), reverse=True)
            fetched_stats = 0
            for fixture in completed:
                if stats["stop_api_requests"]:
                    break
                if fetched_stats >= body.max_match_stats:
                    break
                fixture_id = str(fixture.get("id") or "")
                if not fixture_id:
                    continue
                exists = conn.execute(
                    "SELECT 1 FROM player_match_stats WHERE source='kickoffapi' AND fixture_external_id=? LIMIT 1",
                    (fixture_id,),
                ).fetchone()
                if exists and not body.force_refresh:
                    continue

                if (
                    not body.force_refresh
                    and _fixture_stats_recently_checked(conn, fixture_id)
                ):
                    stats["skipped_recent_empty_stats"] += 1
                    continue

                try:
                    rows, meta = kickoffapi_provider.fetch_player_statistics(fixture_id)
                    stats["api_requests_used"] += 1
                    fetched_stats += 1
                    stats["match_stats_fetched"] += 1
                    rows_saved = _save_fixture_stats(
                        conn, fixture=fixture, rows=rows
                    )
                    stats["match_stat_rows_saved"] += rows_saved

                    _write_state(conn, f"fixture_stats:{fixture_id}", {
                        "fixture_date": fixture.get("date"),
                        "competition": (fixture.get("league") or {}).get("name"),
                        "rows_returned": len(rows),
                        "rows_saved": rows_saved,
                        "daily_remaining": meta.get("rate_limit_daily_remaining"),
                    })
                    conn.commit()
                except Exception as exc:
                    stats["errors"].append(f"Stats match {fixture_id}: {type(exc).__name__}: {str(exc)[:220]}")
                    if getattr(exc, "status_code", None) in (401, 403, 429) or getattr(exc, "code", None):
                        stats["stop_api_requests"] = True
                        break

        finished = _now()
        has_saved_data = bool(
            stats["players_saved"] or stats["match_stat_rows_saved"]
        )

        if stats["errors"]:
            status = "partial" if has_saved_data else "error"
        elif not stats["fixtures_pagination_complete"]:
            status = (
                "partial"
                if stats["fixtures_scanned"] or has_saved_data
                else "error"
            )
        else:
            status = "success"
        with _connect(request) as conn:
            ensure_schema(conn)
            conn.execute(
                """UPDATE player_sync_runs SET finished_at=?, status=?, fixtures_scanned=?,
                   teams_seen=?, squads_fetched=?, players_seen=?, match_stats_fetched=?,
                   api_requests_used=?, details_json=? WHERE run_id=?""",
                (
                    finished, status, stats["fixtures_scanned"], stats["teams_seen"],
                    stats["squads_fetched"], stats["players_seen"], stats["match_stats_fetched"],
                    stats["api_requests_used"], _json(stats), run_id,
                ),
            )
            conn.commit()
        return {"status": status, "run_id": run_id, **stats, "note": "Les données restent dans SQLite. Les effectifs KickoffAPI peuvent provenir de Wikidata CC0 et ne garantissent pas une couverture complète ; les statistiques sont celles des matchs terminés effectivement fournis."}
    except Exception as exc:
        finished = _now()
        stats["errors"].append(f"Collecte: {type(exc).__name__}: {str(exc)[:240]}")
        with _connect(request) as conn:
            ensure_schema(conn)
            conn.execute(
                "UPDATE player_sync_runs SET finished_at=?, status='error', api_requests_used=?, details_json=? WHERE run_id=?",
                (finished, stats["api_requests_used"], _json(stats), run_id),
            )
            conn.commit()
        raise HTTPException(status_code=502, detail={"message": "Synchronisation joueurs interrompue.", "run_id": run_id, "details": stats}) from exc

# MATCHIQ_FPL_MULTISOURCE_V1
from backend.app.player_knowledge_fpl import router as _matchiq_fpl_player_router
router.include_router(_matchiq_fpl_player_router)
