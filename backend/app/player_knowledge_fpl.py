"""Read-only public Fantasy Premier League data collector for MatchIQ.

FPL endpoints are public and do not require an API key. Their availability and
rate limits are not guaranteed by a formal public API contract, so MatchIQ uses
an independent conservative local cap of 20 requests per UTC day.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter()
SOURCE = "fpl"
SOURCE_LABEL = "Fantasy Premier League public feed"
BASE_URL = "https://fantasy.premierleague.com/api"
DAILY_LOCAL_LIMIT = 20
COMPETITION_ID = "39"
COMPETITION_NAME = "Premier League"

# Officially exposed player totals in bootstrap-static/elements and
# element-summary/history. Fields are deliberately preserved under their FPL
# names rather than guessed into metrics that FPL does not report.
METRIC_FIELDS = (
    "total_points", "minutes", "goals_scored", "assists", "clean_sheets",
    "goals_conceded", "own_goals", "penalties_saved", "penalties_missed",
    "yellow_cards", "red_cards", "saves", "bonus", "bps", "influence",
    "creativity", "threat", "ict_index", "starts", "expected_goals",
    "expected_assists", "expected_goal_involvements", "expected_goals_conceded",
    "defensive_contribution", "clearances_blocks_interceptions", "recoveries",
    "tackles", "selected_by_percent",
)


class FPLSyncRequest(BaseModel):
    # Includes only the per-player element-summary calls. The bootstrap and
    # fixtures endpoints add up to two more calls in a run.
    max_player_histories: int = Field(default=18, ge=0, le=18)
    force_refresh: bool = False


class FPLSourceError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _usage_path() -> Path:
    day = datetime.now(timezone.utc).date().isoformat()
    return Path.home() / ".cache" / "matchiq" / "fpl" / f"usage_{day}.json"


def _read_usage() -> dict[str, Any]:
    path = _usage_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("date") == datetime.now(timezone.utc).date().isoformat():
            return {
                "date": data["date"],
                "requests": max(0, int(data.get("requests", 0))),
                "last_request_at": float(data.get("last_request_at", 0)),
            }
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {
        "date": datetime.now(timezone.utc).date().isoformat(),
        "requests": 0,
        "last_request_at": 0.0,
    }


def _claim_request() -> dict[str, int]:
    """Atomically claim one local request slot before going onto the network."""
    path = _usage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    try:
        import fcntl  # Linux/WSL; protects concurrent sync requests.
        with lock_path.open("a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            usage = _read_usage()
            if usage["requests"] >= DAILY_LOCAL_LIMIT:
                raise FPLSourceError(
                    f"Plafond local FPL atteint ({DAILY_LOCAL_LIMIT} requêtes UTC/jour).",
                    status_code=429,
                )
            usage["requests"] += 1
            usage["last_request_at"] = time.time()
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_text(_json(usage), encoding="utf-8")
            temporary.replace(path)
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except ImportError:  # pragma: no cover - WSL/Linux uses fcntl.
        usage = _read_usage()
        if usage["requests"] >= DAILY_LOCAL_LIMIT:
            raise FPLSourceError(
                f"Plafond local FPL atteint ({DAILY_LOCAL_LIMIT} requêtes UTC/jour).",
                status_code=429,
            )
        usage["requests"] += 1
        usage["last_request_at"] = time.time()
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(_json(usage), encoding="utf-8")
        temporary.replace(path)
    return {
        "local_requests_used_today": usage["requests"],
        "local_daily_limit": DAILY_LOCAL_LIMIT,
        "local_requests_remaining": max(0, DAILY_LOCAL_LIMIT - usage["requests"]),
    }


def _get_json(endpoint: str) -> tuple[dict[str, Any] | list[Any], dict[str, int]]:
    # Only these fixed public endpoint patterns are used; no arbitrary URL input.
    if endpoint not in {"bootstrap-static/", "fixtures/"} and not re.fullmatch(
        r"element-summary/[1-9][0-9]*/", endpoint
    ):
        raise FPLSourceError("Endpoint FPL non autorisé.")
    quota = _claim_request()
    request = urllib.request.Request(
        f"{BASE_URL}/{endpoint}",
        headers={
            "Accept": "application/json",
            "User-Agent": "MatchIQ/1.0 (local football statistics collector)",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise FPLSourceError(
            f"FPL HTTP {exc.code} sur {endpoint.split('/')[0]}.",
            status_code=exc.code,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FPLSourceError(
            f"Connexion FPL impossible ({type(exc).__name__})."
        ) from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FPLSourceError("Réponse JSON FPL invalide.") from exc
    if not isinstance(payload, (dict, list)):
        raise FPLSourceError("Format de réponse FPL inattendu.")
    return payload, quota


def _normalize_name(value: str | None) -> str:
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.casefold()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value).split())


def _season_start(value: str | datetime | None = None) -> int:
    if isinstance(value, datetime):
        dt = value
    elif value:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            dt = datetime.now(timezone.utc)
    else:
        dt = datetime.now(timezone.utc)
    return dt.year if dt.month >= 7 else dt.year - 1


def _season_label(season: int) -> str:
    return f"{season}/{(season + 1) % 100:02d}"


def _numeric_or_original(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return value
        try:
            number = float(stripped)
            return int(number) if number.is_integer() else round(number, 4)
        except ValueError:
            return value
    return value


def _extract_metrics(raw: dict[str, Any]) -> dict[str, Any]:
    result = {
        field: _numeric_or_original(raw[field])
        for field in METRIC_FIELDS
        if field in raw and raw[field] is not None
    }
    return result


def _current_season_year(events: list[dict[str, Any]]) -> int:
    for event in events:
        if event.get("is_current") and event.get("deadline_time"):
            return _season_start(event["deadline_time"])
    return _season_start()


def _find_unique_existing_player(conn: sqlite3.Connection, full_name: str) -> str | None:
    """Reuse an existing canonical profile only for a unique exact normalized name."""
    target = _normalize_name(full_name)
    if not target:
        return None
    matches: set[str] = set()
    for row in conn.execute(
        "SELECT player_key, display_name, first_name, last_name "
        "FROM players WHERE entity_type='player'"
    ):
        candidates = {
            _normalize_name(row["display_name"]),
            _normalize_name(f"{row['first_name'] or ''} {row['last_name'] or ''}"),
        }
        if target in candidates:
            matches.add(str(row["player_key"]))
            if len(matches) > 1:
                return None
    return next(iter(matches)) if len(matches) == 1 else None


def _upsert_fpl_player(
    conn: sqlite3.Connection,
    item: dict[str, Any],
    position_by_id: dict[int, str],
) -> str | None:
    try:
        fpl_id = int(item.get("id"))
    except (TypeError, ValueError):
        return None
    if fpl_id <= 0:
        return None
    first = str(item.get("first_name") or "").strip()
    last = str(item.get("second_name") or "").strip()
    full_name = " ".join(part for part in (first, last) if part).strip()
    display = full_name or str(item.get("web_name") or "").strip()
    if not display:
        return None

    existing = conn.execute(
        "SELECT player_key FROM player_external_ids WHERE source=? AND external_id=?",
        (SOURCE, str(fpl_id)),
    ).fetchone()
    player_key = str(existing[0]) if existing else _find_unique_existing_player(conn, display)
    if not player_key:
        player_key = f"fpl:{fpl_id}"

    stamp = _now()
    position = position_by_id.get(int(item.get("element_type") or 0))
    birth_date = item.get("birth_date")
    conn.execute(
        """INSERT INTO players(
             player_key, display_name, first_name, last_name, birth_date,
             nationality, position, height, weight, photo_url,
             created_at, updated_at, last_seen_at, entity_type
           ) VALUES (?, ?, ?, ?, ?, NULL, ?, NULL, NULL, NULL, ?, ?, ?, 'player')
           ON CONFLICT(player_key) DO UPDATE SET
             display_name=CASE WHEN length(excluded.display_name)>length(players.display_name)
                               THEN excluded.display_name ELSE players.display_name END,
             first_name=COALESCE(players.first_name, excluded.first_name),
             last_name=COALESCE(players.last_name, excluded.last_name),
             birth_date=COALESCE(players.birth_date, excluded.birth_date),
             position=COALESCE(players.position, excluded.position),
             updated_at=excluded.updated_at,
             last_seen_at=excluded.last_seen_at""",
        (player_key, display, first or None, last or None, birth_date,
         position, stamp, stamp, stamp),
    )
    conn.execute(
        """INSERT INTO player_external_ids(
             source, external_id, player_key, source_label, raw_json, first_seen_at, last_seen_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(source, external_id) DO UPDATE SET
             source_label=excluded.source_label,
             raw_json=excluded.raw_json,
             last_seen_at=excluded.last_seen_at""",
        (SOURCE, str(fpl_id), player_key, SOURCE_LABEL, _json(item), stamp, stamp),
    )
    return player_key


def _save_season_snapshot(
    conn: sqlite3.Connection,
    *,
    player_key: str,
    season: int,
    raw: dict[str, Any],
    captured_at: str,
    provenance: str,
    appearances: int = 0,
    match_count: int = 0,
) -> None:
    metrics = _extract_metrics(raw)
    existing = conn.execute(
        """SELECT appearances, match_count, metrics_json FROM player_season_stats
           WHERE player_key=? AND source='fpl' AND competition_id=? AND season=?""",
        (player_key, COMPETITION_ID, season),
    ).fetchone()
    if existing and int(existing["match_count"] or 0) > 0 and match_count == 0:
        # A bootstrap refresh must not erase exact appearances reconstructed
        # from a previously imported player history.
        appearances = int(existing["appearances"] or 0)
        match_count = int(existing["match_count"] or 0)
        metrics["appearances"] = appearances
        metrics["appearances_status"] = "verified_from_match_history"
        metrics["match_history_rows"] = match_count
    else:
        metrics["appearances"] = appearances if match_count else None
        metrics["appearances_status"] = (
            "verified_from_match_history" if match_count else "pending_match_history"
        )
        metrics["match_history_rows"] = match_count
    conn.execute(
        """INSERT INTO player_season_stats(
             player_key, source, competition_id, competition_name, season,
             appearances, metrics_json, match_count, captured_at, provenance
           ) VALUES (?, 'fpl', ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(player_key, source, competition_id, season) DO UPDATE SET
             competition_name=excluded.competition_name,
             appearances=CASE WHEN excluded.match_count>0 THEN excluded.appearances
                              ELSE player_season_stats.appearances END,
             metrics_json=excluded.metrics_json,
             match_count=MAX(player_season_stats.match_count, excluded.match_count),
             captured_at=excluded.captured_at,
             provenance=excluded.provenance""",
        (player_key, COMPETITION_ID, COMPETITION_NAME, season,
         appearances, _json(metrics), match_count, captured_at, provenance),
    )


def _set_history_state(
    conn: sqlite3.Connection, fpl_id: int, *, status: str, details: dict[str, Any]
) -> None:
    conn.execute(
        """INSERT INTO player_sync_state(source, job_key, last_success_at, last_status, details_json)
           VALUES ('fpl', ?, ?, ?, ?)
           ON CONFLICT(source, job_key) DO UPDATE SET
             last_success_at=excluded.last_success_at,
             last_status=excluded.last_status,
             details_json=excluded.details_json""",
        (f"history:{fpl_id}", _now(), status, _json(details)),
    )


def _save_player_history(
    conn: sqlite3.Connection,
    *,
    player_key: str,
    fpl_id: int,
    history_payload: dict[str, Any],
    fixture_by_id: dict[int, dict[str, Any]],
    team_by_id: dict[int, str],
    current_season: int,
) -> tuple[int, int, int]:
    history = history_payload.get("history")
    if not isinstance(history, list):
        history = []
    stamp = _now()
    saved_rows = 0
    appearances = 0
    for record in history:
        if not isinstance(record, dict):
            continue
        try:
            fixture_id = int(record.get("fixture"))
        except (TypeError, ValueError):
            continue
        fixture = fixture_by_id.get(fixture_id, {})
        try:
            own_team_id = int(fixture.get("team_h") if record.get("was_home") else fixture.get("team_a"))
        except (TypeError, ValueError):
            own_team_id = 0
        team_name = team_by_id.get(own_team_id)
        kickoff = record.get("kickoff_time") or fixture.get("kickoff_time")
        season = _season_start(kickoff)
        minutes = _numeric_or_original(record.get("minutes"))
        try:
            if int(minutes or 0) > 0 and season == current_season:
                appearances += 1
        except (TypeError, ValueError):
            pass
        conn.execute(
            """INSERT INTO player_match_stats(
                 source, fixture_external_id, player_key, fixture_date,
                 competition_id, competition_name, season, team_name,
                 stats_json, raw_json, captured_at
               ) VALUES ('fpl', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(source, fixture_external_id, player_key) DO UPDATE SET
                 fixture_date=excluded.fixture_date,
                 competition_id=excluded.competition_id,
                 competition_name=excluded.competition_name,
                 season=excluded.season,
                 team_name=COALESCE(excluded.team_name, player_match_stats.team_name),
                 stats_json=excluded.stats_json,
                 raw_json=excluded.raw_json,
                 captured_at=excluded.captured_at""",
            (f"fpl:{fixture_id}", player_key, kickoff, COMPETITION_ID,
             COMPETITION_NAME, season, team_name, _json(record), _json(record), stamp),
        )
        saved_rows += 1

    current_rows = conn.execute(
        """SELECT stats_json FROM player_match_stats
           WHERE source='fpl' AND player_key=? AND competition_id=? AND season=?""",
        (player_key, COMPETITION_ID, current_season),
    ).fetchall()
    match_count = len(current_rows)
    appearances = 0
    for row in current_rows:
        try:
            record = json.loads(row["stats_json"])
            if int(record.get("minutes") or 0) > 0:
                appearances += 1
        except (TypeError, ValueError, json.JSONDecodeError):
            continue

    # Preserve the official cumulative FPL totals; enrich the row with the exact
    # appearances count once the individual history has been retrieved.
    stored = conn.execute(
        """SELECT metrics_json FROM player_season_stats
           WHERE player_key=? AND source='fpl' AND competition_id=? AND season=?""",
        (player_key, COMPETITION_ID, current_season),
    ).fetchone()
    if stored:
        try:
            metrics = json.loads(stored[0])
        except (TypeError, ValueError):
            metrics = {}
        metrics["appearances"] = appearances
        metrics["appearances_status"] = "verified_from_match_history"
        metrics["match_history_rows"] = match_count
        conn.execute(
            """UPDATE player_season_stats SET appearances=?, metrics_json=?,
                 match_count=?, captured_at=?, provenance=?
               WHERE player_key=? AND source='fpl' AND competition_id=? AND season=?""",
            (appearances, _json(metrics), match_count, stamp,
             "Totaux cumulés FPL + nombre d'apparitions vérifié depuis element-summary/history.",
             player_key, COMPETITION_ID, current_season),
        )

    historical_saved = 0
    past = history_payload.get("history_past")
    if isinstance(past, list):
        for snapshot in past:
            if not isinstance(snapshot, dict):
                continue
            label = str(snapshot.get("season_name") or "")
            match = re.match(r"^(20\d{2})/", label)
            if not match:
                continue
            season = int(match.group(1))
            _save_season_snapshot(
                conn, player_key=player_key, season=season, raw=snapshot,
                captured_at=stamp,
                provenance=f"FPL history_past — saison {label}; total fournisseur, non additionné aux autres sources.",
            )
            historical_saved += 1
    return saved_rows, appearances, historical_saved


@contextmanager
def _connect(request: Request):
    path = Path(request.app.state.db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    try:
        from backend.app.player_knowledge import ensure_schema
        ensure_schema(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.get("/api/players/fpl/status")
def fpl_player_status(request: Request):
    usage = _read_usage()
    with _connect(request) as conn:
        players = conn.execute(
            "SELECT COUNT(DISTINCT player_key) FROM player_external_ids WHERE source='fpl'"
        ).fetchone()[0]
        memberships = conn.execute(
            "SELECT COUNT(*) FROM player_team_memberships WHERE source='fpl' AND is_current_confirmed=1"
        ).fetchone()[0]
        match_rows = conn.execute(
            "SELECT COUNT(*) FROM player_match_stats WHERE source='fpl'"
        ).fetchone()[0]
        seasons = conn.execute(
            "SELECT COUNT(*) FROM player_season_stats WHERE source='fpl'"
        ).fetchone()[0]
        histories = conn.execute(
            "SELECT COUNT(*) FROM player_sync_state WHERE source='fpl' AND job_key LIKE 'history:%' AND last_status='success'"
        ).fetchone()[0]
    return {
        "status": "ok",
        "source": SOURCE_LABEL,
        "configured": True,
        "players_imported": int(players),
        "confirmed_current_memberships": int(memberships),
        "match_stat_rows": int(match_rows),
        "season_stat_rows": int(seasons),
        "player_histories_fetched": int(histories),
        "local_requests_used_today": usage["requests"],
        "local_daily_limit": DAILY_LOCAL_LIMIT,
        "local_requests_remaining": max(0, DAILY_LOCAL_LIMIT - usage["requests"]),
        "note": "Source publique FPL sans clé. API non officielle, disponibilité et limites distantes non garanties; plafond local indépendant de 20 appels UTC/jour.",
    }


def _select_history_candidates(
    conn: sqlite3.Connection,
    pending_history: list[tuple[int, str, dict[str, Any]]],
    max_player_histories: int,
    force_refresh: bool,
) -> list[tuple[int, str, dict[str, Any]]]:
    """Select only the requested number of player histories; zero means none."""
    limit = max(0, int(max_player_histories))
    if limit == 0:
        return []

    selected = []
    for candidate in pending_history:
        fpl_id = candidate[0]
        state = conn.execute(
            "SELECT last_status FROM player_sync_state "
            "WHERE source='fpl' AND job_key=?",
            (f"history:{fpl_id}",),
        ).fetchone()

        if state and state[0] == "success" and not force_refresh:
            continue

        selected.append(candidate)
        if len(selected) >= limit:
            break

    return selected


@router.post("/api/players/sync/fpl")
def sync_fpl_players(request: Request, body: FPLSyncRequest | None = None):
    body = body or FPLSyncRequest()
    run_id = str(uuid.uuid4())
    started = _now()
    usage_before = _read_usage()["requests"]
    stats: dict[str, Any] = {
        "players_received": 0,
        "profiles_saved": 0,
        "players_linked_to_existing_profiles": 0,
        "current_season_rows_saved": 0,
        "historical_season_rows_saved": 0,
        "histories_fetched": 0,
        "match_stat_rows_saved": 0,
        "history_rows_with_appearances": 0,
        "api_requests_used": 0,
        "errors": [],
    }

    with _connect(request) as conn:
        conn.execute(
            "INSERT INTO player_sync_runs(run_id, source, started_at, status) VALUES (?, 'fpl', ?, 'running')",
            (run_id, started),
        )

    try:
        bootstrap, _ = _get_json("bootstrap-static/")
        if not isinstance(bootstrap, dict):
            raise FPLSourceError("bootstrap-static FPL ne renvoie pas un objet.")
        elements = bootstrap.get("elements")
        teams = bootstrap.get("teams")
        element_types = bootstrap.get("element_types")
        events = bootstrap.get("events")
        if not all(isinstance(value, list) for value in (elements, teams, element_types, events)):
            raise FPLSourceError("Structure bootstrap-static FPL incomplète.")

        current_season = _current_season_year(events)
        team_by_id = {
            int(team["id"]): str(team.get("name") or "")
            for team in teams
            if isinstance(team, dict) and str(team.get("id", "")).isdigit()
        }
        position_by_id = {
            int(item["id"]): str(item.get("singular_name") or "")
            for item in element_types
            if isinstance(item, dict) and str(item.get("id", "")).isdigit()
        }
        stats["players_received"] = len(elements)

        fixture_payload: list[dict[str, Any]] = []
        fixture_index_available = True
        # The fixture index is one request and allows us to store each player's
        # club at the time of the match, including mid-season transfers. It is
        # optional: a failure must not discard the valid bootstrap season totals.
        if body.max_player_histories > 0:
            try:
                fixture_result, _ = _get_json("fixtures/")
                if isinstance(fixture_result, list):
                    fixture_payload = [item for item in fixture_result if isinstance(item, dict)]
                else:
                    fixture_index_available = False
                    stats["errors"].append("Index FPL des rencontres : format inattendu; les totaux de saison restent importables.")
            except Exception as exc:
                fixture_index_available = False
                stats["errors"].append(
                    f"Index FPL des rencontres indisponible : {type(exc).__name__}: {str(exc)[:160]}"
                )
        fixture_by_id = {
            int(item["id"]): item
            for item in fixture_payload
            if str(item.get("id", "")).isdigit()
        }

        with _connect(request) as conn:
            # FPL is the only source allowed to confirm these specific current
            # roster memberships. Other providers' unverified records remain untouched.
            conn.execute(
                """UPDATE player_team_memberships
                   SET is_current_confirmed=0, membership_status='previously_observed_fpl'
                   WHERE source='fpl' AND is_current_confirmed=1"""
            )
            pending_history: list[tuple[int, str, dict[str, Any]]] = []
            for item in elements:
                if not isinstance(item, dict):
                    continue
                player_key = _upsert_fpl_player(conn, item, position_by_id)
                if not player_key:
                    continue
                stats["profiles_saved"] += 1
                # Exact unique full-name matches reuse an existing canonical profile.
                external = conn.execute(
                    "SELECT player_key FROM player_external_ids WHERE source='fpl' AND external_id=?",
                    (str(item.get("id")),),
                ).fetchone()
                if external and str(external[0]) != f"fpl:{item.get('id')}":
                    stats["players_linked_to_existing_profiles"] += 1

                team_id = item.get("team")
                team_name = team_by_id.get(int(team_id)) if str(team_id or "").isdigit() else None
                if team_id and team_name:
                    conn.execute(
                        """INSERT INTO player_team_memberships(
                             source, source_label, team_external_id, team_name, player_key,
                             position, shirt_number, observed_at, raw_json,
                             membership_status, is_current_confirmed
                           ) VALUES ('fpl', ?, ?, ?, ?, ?, ?, ?, ?, 'current_fpl_roster', 1)
                           ON CONFLICT(source, team_external_id, player_key) DO UPDATE SET
                             source_label=excluded.source_label,
                             team_name=excluded.team_name,
                             position=COALESCE(excluded.position, player_team_memberships.position),
                             shirt_number=COALESCE(excluded.shirt_number, player_team_memberships.shirt_number),
                             observed_at=excluded.observed_at,
                             raw_json=excluded.raw_json,
                             membership_status='current_fpl_roster',
                             is_current_confirmed=1""",
                        (SOURCE_LABEL, str(team_id), team_name, player_key,
                         position_by_id.get(int(item.get("element_type") or 0)),
                         item.get("squad_number"), _now(), _json(item)),
                    )

                _save_season_snapshot(
                    conn, player_key=player_key, season=current_season, raw=item,
                    captured_at=_now(),
                    provenance=(
                        f"FPL bootstrap-static/elements — saison {_season_label(current_season)}. "
                        "Totaux officiels du fournisseur; apparitions exactes complétées après import de l'historique individuel."
                    ),
                )
                stats["current_season_rows_saved"] += 1

                try:
                    fpl_id = int(item.get("id"))
                    minutes = float(item.get("minutes") or 0)
                except (TypeError, ValueError):
                    continue
                if minutes > 0:
                    pending_history.append((fpl_id, player_key, item))

            # Highest-minute players are processed first; completed IDs are
            # skipped on the next run, so repeated runs progressively cover the league.
            pending_history.sort(
                key=lambda row: (float(row[2].get("total_points") or 0), float(row[2].get("minutes") or 0)),
                reverse=True,
            )
            selected = _select_history_candidates(
                conn,
                pending_history,
                body.max_player_histories,
                body.force_refresh,
            )
            conn.commit()

        for fpl_id, player_key, item in selected:
            if _read_usage()["requests"] >= DAILY_LOCAL_LIMIT:
                break
            try:
                history_payload, _ = _get_json(f"element-summary/{fpl_id}/")
                if not isinstance(history_payload, dict):
                    raise FPLSourceError("element-summary FPL ne renvoie pas un objet.")
                with _connect(request) as conn:
                    rows, appearances, historical = _save_player_history(
                        conn, player_key=player_key, fpl_id=fpl_id,
                        history_payload=history_payload,
                        fixture_by_id=fixture_by_id, team_by_id=team_by_id,
                        current_season=current_season,
                    )
                    _set_history_state(
                        conn, fpl_id, status="success",
                        details={"rows_saved": rows, "appearances": appearances,
                                 "historical_seasons": historical, "season": current_season},
                    )
                stats["histories_fetched"] += 1
                stats["match_stat_rows_saved"] += rows
                stats["history_rows_with_appearances"] += appearances
                stats["historical_season_rows_saved"] += historical
            except Exception as exc:
                stats["errors"].append(
                    f"Historique joueur {fpl_id}: {type(exc).__name__}: {str(exc)[:180]}"
                )
                if getattr(exc, "status_code", None) in (401, 403, 429):
                    break

        status = "success" if not stats["errors"] else (
            "partial" if stats["profiles_saved"] or stats["match_stat_rows_saved"] else "error"
        )
    except Exception as exc:
        stats["errors"].append(f"Collecte FPL: {type(exc).__name__}: {str(exc)[:220]}")
        status = "error"

    usage_after = _read_usage()["requests"]
    stats["api_requests_used"] = max(0, usage_after - usage_before)
    stats["local_requests_used_today"] = usage_after
    stats["local_daily_limit"] = DAILY_LOCAL_LIMIT
    stats["local_requests_remaining"] = max(0, DAILY_LOCAL_LIMIT - usage_after)
    stats["current_season"] = current_season if "current_season" in locals() else None
    stats["run_id"] = run_id
    finished = _now()
    with _connect(request) as conn:
        conn.execute(
            """UPDATE player_sync_runs SET finished_at=?, status=?, players_seen=?,
                 match_stats_fetched=?, api_requests_used=?, details_json=?
               WHERE run_id=?""",
            (finished, status, stats.get("players_received", 0),
             stats.get("histories_fetched", 0),
             stats["api_requests_used"], _json(stats), run_id),
        )
    return {"status": status, "source": SOURCE_LABEL, **stats}
