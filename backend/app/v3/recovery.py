"""Récupération opérationnelle des résultats et traçabilité (MatchIQ 3.1).

Principes :
- un score n'est retenu que si la source déclare explicitement le match terminé
  (`FINISHED`, statut ESPN `post` + `completed=true`, ou `FT/AET/PEN`) ;
- un score existant n'est jamais écrasé : un désaccord part en file de conflit ;
- une correspondance n'est appliquée que si l'identité (famille de compétition,
  jour UTC, équipes normalisées) est unique, ou si un lien fournisseur existe ;
- chaque observation est conservée dans `matchiq_match_observations` ;
- chaque rencontre sans score reçoit une catégorie dans
  `matchiq_fixture_resolution` ;
- les statistiques joueurs reçoivent trois niveaux de liaison, sans modifier
  les données source.

Aucune fonction de ce module n'effectue d'appel réseau.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Iterable

from backend.app.match_identity import (
    competition_family,
    normalize_source,
    normalize_team,
    parse_datetime,
)
from backend.app.v2.journal import fixture_key, settle_fixture

FINAL_STATUSES = {
    "football_data_org": {"FINISHED", "AFTER_EXTRA_TIME", "PENALTY_SHOOTOUT"},
    "espn": {"POST"},
    "api_football": {"FT", "AET", "PEN"},
}

SOURCE_PRIORITY = {
    "api_football": 6,
    "football_data_org": 5,
    "espn": 4,
    "openligadb": 3,
    "openfootball": 2,
}


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _score(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        if value is None or str(value).strip() == "":
            return None
        result = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return result if 0 <= result <= 99 else None


def _kickoff(row: dict[str, Any]) -> datetime | None:
    return parse_datetime(row.get("kickoff"))


def _source(row: dict[str, Any]) -> str:
    raw = str(row.get("data_source") or row.get("source") or "").strip()
    return normalize_source(raw) or raw.casefold()


def _external_id(row: dict[str, Any]) -> str:
    if row.get("external_id") is not None:
        return str(row["external_id"])
    raw = str(row.get("id") or "")
    if ":" in raw and raw.split(":", 1)[0] in {
        "api-football", "football-data-org", "openligadb", "openfootball"
    }:
        return raw.split(":", 1)[1]
    if raw.startswith("openligadb-"):
        return raw.split("-", 1)[1]
    match = re.match(r"espn-(.+)-(\d+)$", raw)
    if match:
        return f"{match.group(1)}:{match.group(2)}"
    return raw


def result_status(row: dict[str, Any]) -> str:
    source = _source(row)
    if source == "football_data_org":
        return str(row.get("status") or "").strip().upper()
    if source == "espn":
        state = str(row.get("espn_status") or row.get("status") or "").strip().lower()
        if row.get("espn_completed") is False:
            return state.upper()
        return "POST" if state == "post" else state.upper()
    if source == "api_football":
        return str(row.get("fixture_status") or row.get("status") or "").strip().upper()
    return str(row.get("status") or row.get("fixture_status") or "").strip().upper()


def is_final_result(row: dict[str, Any]) -> bool:
    source = _source(row)
    status = result_status(row)
    if status not in FINAL_STATUSES.get(source, set()):
        return False
    return _score(row.get("home_score")) is not None and _score(row.get("away_score")) is not None


def normalize_result(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not is_final_result(row):
        return None
    kickoff = _kickoff(row)
    if kickoff is None:
        return None
    home = str(row.get("home_team") or "").strip()
    away = str(row.get("away_team") or "").strip()
    if not home or not away or home.casefold() == away.casefold():
        return None
    source = _source(row)
    return {
        "source": source,
        "source_label": str(row.get("data_source") or source),
        "external_id": _external_id(row),
        "source_id": str(row.get("id") or ""),
        "competition": str(row.get("competition") or ""),
        "home_team": home,
        "away_team": away,
        "kickoff": kickoff.isoformat(),
        "home_score": _score(row.get("home_score")),
        "away_score": _score(row.get("away_score")),
        "status": result_status(row),
        "observed_at": str(row.get("updated_at") or _now().isoformat()),
        "raw": row,
    }


def fixture_identity(row: dict[str, Any]) -> tuple[str, str, str, str] | None:
    kickoff = _kickoff(row)
    if kickoff is None:
        return None
    family = competition_family(row.get("competition"))
    home = normalize_team(row.get("home_team"), row.get("competition"))
    away = normalize_team(row.get("away_team"), row.get("competition"))
    if not family or not home or not away or home == away:
        return None
    return (family, kickoff.date().isoformat(), home, away)


def ensure_recovery_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS matchiq_fixture_resolution (
          match_id TEXT PRIMARY KEY,
          category TEXT NOT NULL,
          status TEXT,
          source TEXT,
          external_id TEXT,
          confidence TEXT,
          planned_home_score INTEGER,
          planned_away_score INTEGER,
          previous_home_score INTEGER,
          previous_away_score INTEGER,
          first_seen_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          notes TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_matchiq_fixture_resolution_category
          ON matchiq_fixture_resolution(category);

        CREATE TABLE IF NOT EXISTS matchiq_player_match_links (
          source TEXT NOT NULL,
          player_key TEXT NOT NULL,
          fixture_date TEXT NOT NULL,
          team_name TEXT NOT NULL,
          fixture_external_id TEXT,
          link_status TEXT NOT NULL,
          historical_fixture_key TEXT,
          evidence TEXT NOT NULL,
          created_at TEXT NOT NULL,
          PRIMARY KEY(source, player_key, fixture_date, team_name)
        );
        CREATE INDEX IF NOT EXISTS idx_matchiq_player_match_links_status
          ON matchiq_player_match_links(link_status);

        CREATE TABLE IF NOT EXISTS matchiq_official_standings (
          competition_code TEXT PRIMARY KEY,
          competition_name TEXT,
          season TEXT,
          payload_json TEXT NOT NULL,
          fetched_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS matchiq_provider_fixtures (
          source TEXT NOT NULL,
          provider_fixture_id TEXT NOT NULL,
          competition TEXT,
          home_team TEXT,
          away_team TEXT,
          kickoff TEXT,
          home_score INTEGER,
          away_score INTEGER,
          canonical_id TEXT,
          canonical_kind TEXT,
          link_status TEXT NOT NULL,
          evidence TEXT NOT NULL,
          observed_at TEXT NOT NULL,
          PRIMARY KEY(source, provider_fixture_id)
        );
        CREATE INDEX IF NOT EXISTS idx_matchiq_provider_fixtures_status
          ON matchiq_provider_fixtures(link_status);
        """
    )
    conn.commit()


def _upsert_link(
    conn: sqlite3.Connection,
    *,
    match_id: str,
    source: str,
    external_id: str,
    source_label: str,
    observed_at: str,
) -> None:
    scope = external_id.split(":", 1)[0] if source == "espn" and ":" in external_id else None
    conn.execute(
        "INSERT OR IGNORE INTO matchiq_match_sources"
        "(entity_type, match_id, source, source_label, external_id, source_scope, "
        "identifier_kind, registered_at, last_seen_at, record_updated_at) "
        "VALUES ('fixture',?,?,?,?,?,?,?,?,?)",
        (
            match_id, source, source_label, external_id, scope, "provider_id",
            observed_at, observed_at, observed_at,
        ),
    )


def backfill_fixture_source_links(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> int:
    """Enregistre le lien fournisseur déductible de l'identifiant maître."""
    ensure_recovery_tables(conn)
    stamp = _now(now).isoformat()
    inserted = 0
    for row in conn.execute(
        "SELECT id, data_source FROM matches WHERE id NOT LIKE 'consolidated:%' "
        "AND id NOT LIKE 'recovered:%'"
    ):
        source = _source(dict(row))
        external_id = _external_id(dict(row))
        if not source or not external_id:
            continue
        scope = external_id.split(":", 1)[0] if source == "espn" and ":" in external_id else None
        cursor = conn.execute(
            "INSERT OR IGNORE INTO matchiq_match_sources"
            "(entity_type, match_id, source, source_label, external_id, source_scope, "
            "identifier_kind, registered_at, last_seen_at, record_updated_at) "
            "VALUES ('fixture',?,?,?,?,?,?,?,?,?)",
            (row["id"], source, str(row["data_source"] or source), external_id,
             scope, "provider_id", stamp, stamp, stamp),
        )
        inserted += cursor.rowcount
    conn.commit()
    return inserted


def _record_observation(
    conn: sqlite3.Connection,
    *,
    match_id: str,
    source: str,
    source_label: str,
    external_id: str,
    field: str,
    value: Any,
    observed_at: str,
) -> None:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    existing = conn.execute(
        "SELECT 1 FROM matchiq_match_observations "
        "WHERE match_id=? AND source=? AND external_id=? AND field_name=? "
        "AND value_json=? AND observation_kind='refresh' LIMIT 1",
        (match_id, source, external_id, field, encoded),
    ).fetchone()
    if existing is not None:
        return
    conn.execute(
        "INSERT INTO matchiq_match_observations"
        "(entity_type, match_id, source, source_label, external_id, field_name, "
        "value_json, observed_at, record_updated_at, observation_kind) "
        "VALUES ('fixture',?,?,?,?,?,?,?,?, 'refresh')",
        (match_id, source, source_label, external_id, field, encoded, observed_at, observed_at),
    )


def _set_resolution(
    conn: sqlite3.Connection,
    *,
    match_id: str,
    category: str,
    now: str,
    status: str | None = None,
    source: str | None = None,
    external_id: str | None = None,
    confidence: str | None = None,
    planned_home: int | None = None,
    planned_away: int | None = None,
    previous_home: int | None = None,
    previous_away: int | None = None,
    notes: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO matchiq_fixture_resolution"
        "(match_id, category, status, source, external_id, confidence, "
        "planned_home_score, planned_away_score, previous_home_score, "
        "previous_away_score, first_seen_at, updated_at, notes) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(match_id) DO UPDATE SET "
        "category=excluded.category, status=excluded.status, source=excluded.source, "
        "external_id=excluded.external_id, confidence=excluded.confidence, "
        "planned_home_score=excluded.planned_home_score, "
        "planned_away_score=excluded.planned_away_score, "
        "previous_home_score=COALESCE(matchiq_fixture_resolution.previous_home_score, excluded.previous_home_score), "
        "previous_away_score=COALESCE(matchiq_fixture_resolution.previous_away_score, excluded.previous_away_score), "
        "updated_at=excluded.updated_at, notes=excluded.notes",
        (
            match_id, category, status, source, external_id, confidence,
            planned_home, planned_away, previous_home, previous_away,
            now, now, notes,
        ),
    )


def seed_resolution(conn: sqlite3.Connection, *, now: datetime | None = None) -> int:
    """Inscrit chaque fixture passée sans score avant toute récupération."""
    ensure_recovery_tables(conn)
    stamp = _now(now).isoformat()
    rows = conn.execute(
        "SELECT id, kickoff, home_score, away_score FROM matches "
        "WHERE (home_score IS NULL OR away_score IS NULL) AND kickoff < ?",
        (stamp,),
    ).fetchall()
    written = 0
    for row in rows:
        existed = conn.execute(
            "SELECT 1 FROM matchiq_fixture_resolution WHERE match_id=?", (row["id"],)
        ).fetchone()
        if existed is None:
            conn.execute(
                "INSERT INTO matchiq_fixture_resolution"
                "(match_id, category, previous_home_score, previous_away_score, "
                "first_seen_at, updated_at, notes) VALUES (?,?,?,?,?,?,?)",
                (
                    row["id"], "pending", row["home_score"], row["away_score"],
                    stamp, stamp, "Fixture passée sans score au début de la récupération.",
                ),
            )
            written += 1
    conn.commit()
    return written


def build_result_plan(
    conn: sqlite3.Connection,
    results: Iterable[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Planifie les mises à jour sans écrire dans la base."""
    result_rows = list(results)
    reference = _now(now)
    matches = [dict(row) for row in conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score "
        "FROM matches"
    )]
    links = {
        (str(row["source"]), str(row["external_id"])): str(row["match_id"])
        for row in conn.execute(
            "SELECT source, external_id, match_id FROM matchiq_match_sources "
            "WHERE entity_type='fixture'"
        )
    }
    historical = [dict(row) for row in conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score "
        "FROM historical_matches"
    )]

    all_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    unscored_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in matches:
        ident = fixture_identity(row)
        if ident is None:
            continue
        all_index[ident].append(row)
        kickoff = _kickoff(row)
        if (row["home_score"] is None or row["away_score"] is None) and kickoff and kickoff < reference:
            unscored_index[ident].append(row)

    history_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in historical:
        ident = fixture_identity(row)
        if ident is not None:
            history_index[ident].append(row)

    items: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    planned: dict[str, int] = {}
    planned_new: dict[tuple[str, str, str, str], tuple[int, int]] = {}

    for position, raw in enumerate(result_rows):
        result = normalize_result(raw)
        if result is None:
            skipped.append({"position": position, "reason": "not_final_or_invalid"})
            continue
        ident = fixture_identity(result)
        if ident is None:
            ambiguous.append({"position": position, "reason": "invalid_identity", "result": result})
            continue

        target = None
        link_id = links.get((result["source"], result["external_id"]))
        if link_id and any(row["id"] == link_id for row in matches):
            target = next(row for row in matches if row["id"] == link_id)
        else:
            candidates = unscored_index.get(ident, [])
            if len(candidates) == 1:
                target = candidates[0]
            elif len(candidates) > 1:
                ambiguous.append({
                    "position": position,
                    "reason": "multiple_unscored_candidates",
                    "match_ids": [row["id"] for row in candidates],
                    "result": result,
                })
                continue

        if target is None:
            existing = all_index.get(ident, [])
            if len(existing) == 1:
                target = existing[0]
            elif len(existing) > 1:
                ambiguous.append({
                    "position": position,
                    "reason": "multiple_fixtures_same_identity",
                    "match_ids": [row["id"] for row in existing],
                    "result": result,
                })
                continue

        if target is not None:
            previous_home, previous_away = target["home_score"], target["away_score"]
            new_home, new_away = result["home_score"], result["away_score"]
            if (previous_home is None or previous_away is None):
                if target["id"] in planned:
                    if (planned[target["id"]], planned.get(target["id"] + ":away")) != (new_home, new_away):
                        ambiguous.append({
                            "position": position,
                            "reason": "two_sources_disagree_before_write",
                            "match_id": target["id"],
                            "result": result,
                        })
                    continue
                planned[target["id"]] = new_home
                planned[target["id"] + ":away"] = new_away
                items.append({
                    "action": "update",
                    "match_id": target["id"],
                    "previous_home": previous_home,
                    "previous_away": previous_away,
                    **result,
                })
            elif int(previous_home) == new_home and int(previous_away) == new_away:
                items.append({
                    "action": "confirm",
                    "match_id": target["id"],
                    "previous_home": previous_home,
                    "previous_away": previous_away,
                    **result,
                })
            else:
                items.append({
                    "action": "conflict",
                    "match_id": target["id"],
                    "previous_home": previous_home,
                    "previous_away": previous_away,
                    **result,
                })
            continue

        in_history = history_index.get(ident, [])
        if in_history:
            same = [
                row for row in in_history
                if int(row["home_score"]) == result["home_score"]
                and int(row["away_score"]) == result["away_score"]
            ]
            items.append({
                "action": "already_in_history" if same else "history_conflict",
                "match_id": str(in_history[0]["id"]),
                "previous_home": in_history[0]["home_score"],
                "previous_away": in_history[0]["away_score"],
                **result,
            })
            continue

        if ident in planned_new:
            known = planned_new[ident]
            if known != (result["home_score"], result["away_score"]):
                ambiguous.append({
                    "position": position,
                    "reason": "new_historical_sources_disagree",
                    "identity": list(ident),
                    "result": result,
                })
            continue
        planned_new[ident] = (result["home_score"], result["away_score"])
        items.append({"action": "insert_historical", "match_id": None, **result})

    return {
        "generated_at": reference.isoformat(),
        "status": "review_required" if ambiguous else "ready",
        "summary": {
            "results_received": len(result_rows),
            "updates": sum(1 for item in items if item["action"] == "update"),
            "confirmed": sum(1 for item in items if item["action"] == "confirm"),
            "conflicts": sum(1 for item in items if item["action"] in {"conflict", "history_conflict"}),
            "new_historical": sum(1 for item in items if item["action"] == "insert_historical"),
            "already_in_history": sum(1 for item in items if item["action"] == "already_in_history"),
            "ambiguous": len(ambiguous),
            "skipped": len(skipped),
        },
        "items": items,
        "ambiguous": ambiguous,
        "skipped": skipped,
    }


def _insert_conflict(
    conn: sqlite3.Connection,
    *,
    match_id: str,
    field: str,
    previous: Any,
    incoming: Any,
    source: str,
    now: str,
) -> None:
    details = json.dumps(
        {
            "field": field,
            "observations": [
                {"source": "matchiq", "value": previous},
                {"source": source, "value": incoming},
            ],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    existing = conn.execute(
        "SELECT 1 FROM matchiq_match_conflicts WHERE entity_type='fixture' "
        "AND match_id=? AND field_name=? AND status='open' AND details_json=? LIMIT 1",
        (match_id, field, details),
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO matchiq_match_conflicts"
            "(entity_type, match_id, field_name, status, details_json, detected_at) "
            "VALUES ('fixture',?,?, 'open', ?, ?)",
            (match_id, field, details, now),
        )


def apply_result_plan(
    conn: sqlite3.Connection,
    plan: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Applique un plan : mises à jour, confirmations, conflits, historiques."""
    ensure_recovery_tables(conn)
    stamp = _now(now).isoformat()
    counts = Counter()
    history_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score "
        "FROM historical_matches"
    ):
        ident = fixture_identity(dict(row))
        if ident is not None:
            history_index[ident].append(dict(row))
    for item in plan.get("items") or []:
        action = item["action"]
        source = item["source"]
        external_id = item["external_id"]
        match_id = item.get("match_id")
        home, away = item["home_score"], item["away_score"]

        if action == "update":
            cursor = conn.execute(
                "UPDATE matches SET home_score=?, away_score=?, updated_at=? "
                "WHERE id=? AND home_score IS NULL AND away_score IS NULL",
                (home, away, stamp, match_id),
            )
            if cursor.rowcount:
                counts["updated"] += 1
                _record_observation(conn, match_id=match_id, source=source,
                                   source_label=item["source_label"], external_id=external_id,
                                   field="home_score", value=home, observed_at=stamp)
                _record_observation(conn, match_id=match_id, source=source,
                                   source_label=item["source_label"], external_id=external_id,
                                   field="away_score", value=away, observed_at=stamp)
                _upsert_link(conn, match_id=match_id, source=source,
                             external_id=external_id, source_label=item["source_label"],
                             observed_at=stamp)
                _set_resolution(conn, match_id=match_id, category="resolved", now=stamp,
                                status=item["status"], source=source,
                                external_id=external_id, confidence="confirmed",
                                planned_home=home, planned_away=away,
                                previous_home=item.get("previous_home"),
                                previous_away=item.get("previous_away"),
                                notes="Score importé depuis une source finale.")
            else:
                current = conn.execute(
                    "SELECT home_score, away_score FROM matches WHERE id=?", (match_id,)
                ).fetchone()
                if current and int(current["home_score"]) == home and int(current["away_score"]) == away:
                    counts["confirmed"] += 1
                else:
                    counts["conflicts"] += 1
                    _insert_conflict(conn, match_id=match_id, field="home_score",
                                     previous=current["home_score"] if current else None,
                                     incoming=home, source=source, now=stamp)
                    _insert_conflict(conn, match_id=match_id, field="away_score",
                                     previous=current["away_score"] if current else None,
                                     incoming=away, source=source, now=stamp)
                    _set_resolution(conn, match_id=match_id, category="conflict", now=stamp,
                                    status=item["status"], source=source,
                                    external_id=external_id, confidence="conflict",
                                    planned_home=home, planned_away=away,
                                    previous_home=current["home_score"] if current else None,
                                    previous_away=current["away_score"] if current else None,
                                    notes="Score existant conservé ; divergence en file.")

        elif action == "confirm":
            counts["confirmed"] += 1
            _record_observation(conn, match_id=match_id, source=source,
                               source_label=item["source_label"], external_id=external_id,
                               field="home_score", value=home, observed_at=stamp)
            _record_observation(conn, match_id=match_id, source=source,
                               source_label=item["source_label"], external_id=external_id,
                               field="away_score", value=away, observed_at=stamp)
            _upsert_link(conn, match_id=match_id, source=source,
                         external_id=external_id, source_label=item["source_label"],
                         observed_at=stamp)
            _set_resolution(conn, match_id=match_id, category="resolved", now=stamp,
                            status=item["status"], source=source,
                            external_id=external_id, confidence="confirmed",
                            planned_home=home, planned_away=away,
                            previous_home=item.get("previous_home"),
                            previous_away=item.get("previous_away"),
                            notes="Score déjà présent et confirmé par une source finale.")

        elif action in {"conflict", "history_conflict"}:
            counts["conflicts"] += 1
            _insert_conflict(conn, match_id=str(match_id), field="home_score",
                             previous=item.get("previous_home"), incoming=home,
                             source=source, now=stamp)
            _insert_conflict(conn, match_id=str(match_id), field="away_score",
                             previous=item.get("previous_away"), incoming=away,
                             source=source, now=stamp)
            if action == "conflict":
                _set_resolution(conn, match_id=str(match_id), category="conflict", now=stamp,
                                status=item["status"], source=source,
                                external_id=external_id, confidence="conflict",
                                planned_home=home, planned_away=away,
                                previous_home=item.get("previous_home"),
                                previous_away=item.get("previous_away"),
                                notes="Conflit de score isolé, score initial conservé.")

        elif action == "insert_historical":
            ident = fixture_identity(item)
            existing = history_index.get(ident, [None])[0] if ident is not None else None
            if existing is not None:
                if int(existing["home_score"]) == home and int(existing["away_score"]) == away:
                    counts["already_in_history"] += 1
                else:
                    counts["conflicts"] += 1
                    _insert_conflict(conn, match_id=str(existing["id"]), field="home_score",
                                     previous=existing["home_score"], incoming=home,
                                     source=source, now=stamp)
                    _insert_conflict(conn, match_id=str(existing["id"]), field="away_score",
                                     previous=existing["away_score"], incoming=away,
                                     source=source, now=stamp)
            else:
                stable = "|".join((source, external_id, ident[0], ident[1], ident[2], ident[3]))
                history_id = "recovered:" + hashlib.sha1(stable.encode("utf-8")).hexdigest()[:24]
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO historical_matches"
                    "(id, competition, home_team, away_team, kickoff, home_score, "
                    "away_score, data_source, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (history_id, item["competition"], item["home_team"], item["away_team"],
                     item["kickoff"], home, away, source, stamp),
                )
                if cursor.rowcount:
                    counts["historical_inserted"] += 1
                    history_index[ident].append({
                        "id": history_id, "home_score": home, "away_score": away,
                    })
        elif action == "already_in_history":
            counts["already_in_history"] += 1
    conn.commit()
    return dict(counts)


def classify_unscored(
    conn: sqlite3.Connection,
    *,
    result_identities: Iterable[tuple[str, str, str, str]] = (),
    now: datetime | None = None,
) -> dict[str, Any]:
    """Attribue une catégorie documentée à chaque fixture passée sans score."""
    ensure_recovery_tables(conn)
    reference = _now(now)
    stamp = reference.isoformat()
    source_idents = set(result_identities)
    rows = [dict(row) for row in conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score "
        "FROM matches WHERE (home_score IS NULL OR away_score IS NULL) AND kickoff < ?",
        (stamp,),
    )]
    all_rows = [dict(row) for row in conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score FROM matches"
    )]
    index: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in all_rows:
        ident = fixture_identity(row)
        if ident is not None:
            index[ident].append(row)
    history_index: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score "
        "FROM historical_matches"
    ):
        ident = fixture_identity(dict(row))
        if ident is not None:
            history_index[ident].append(dict(row))

    counts = Counter()
    for row in rows:
        ident = fixture_identity(row)
        if ident is None:
            category, notes = "identity_ambiguous", "Équipe ou compétition non normalisable."
        elif len(index.get(ident, [])) > 1:
            category, notes = "duplicate_fixture", "Plusieurs fixtures partagent la même identité."
        elif ident in source_idents:
            category, notes = "result_unmatched", "Un résultat source existe mais n'a pas été appliqué."
        elif ident in history_index:
            category, notes = "result_available_in_history", "Un résultat historique existe pour cette identité."
        else:
            category, notes = "no_result_found", "Aucun résultat final trouvé dans les sources consultées."
        counts[category] += 1
        _set_resolution(conn, match_id=row["id"], category=category, now=stamp,
                        previous_home=row["home_score"], previous_away=row["away_score"],
                        notes=notes)
    conn.commit()
    return {"unscored": len(rows), "categories": dict(counts)}


def _provider_groups(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Reconstruit les fixtures fournisseurs à partir des lignes de stats.

    FPL expose `fixture`, `was_home`, l'adversaire et le score dans le JSON
    brut : on peut donc identifier le match sans deviner par ressemblance.
    KickoffAPI expose `fixtureId` et deux libellés d'équipes ; l'orientation
    est testée dans les deux sens, jamais choisie au hasard.
    """
    rows = [dict(row) for row in conn.execute(
        "SELECT source, fixture_external_id, fixture_date, competition_name, "
        "team_name, raw_json FROM player_match_stats "
        "WHERE fixture_external_id IS NOT NULL AND fixture_external_id != ''"
    )]
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[(str(row["source"]), str(row["fixture_external_id"]))].append(row)

    groups: list[dict[str, Any]] = []
    for (source, provider_id), members in grouped.items():
        first = members[0]
        try:
            raw = json.loads(first.get("raw_json") or "{}")
        except (TypeError, ValueError):
            raw = {}
        if source == "fpl":
            home: Counter[str] = Counter()
            away: Counter[str] = Counter()
            for member in members:
                try:
                    payload = json.loads(member.get("raw_json") or "{}")
                except (TypeError, ValueError):
                    continue
                team = str(member.get("team_name") or "").strip()
                if not team:
                    continue
                (home if payload.get("was_home") else away)[team] += 1
            if not home or not away:
                continue
            groups.append({
                "source": source,
                "provider_fixture_id": provider_id,
                "provider_numeric_id": None,
                "competition": "Angleterre · Premier League",
                "home_team": home.most_common(1)[0][0],
                "away_team": away.most_common(1)[0][0],
                "kickoff": raw.get("kickoff_time") or first.get("fixture_date"),
                "home_score": _score(raw.get("team_h_score")),
                "away_score": _score(raw.get("team_a_score")),
                "evidence": {
                    "provider": "FPL",
                    "fixture": raw.get("fixture"),
                    "was_home_counts": dict(home),
                    "away_counts": dict(away),
                    "score": [raw.get("team_h_score"), raw.get("team_a_score")],
                },
            })
        elif source == "kickoffapi":
            teams = sorted({str(member.get("team_name") or "").strip()
                            for member in members if member.get("team_name")})
            if len(teams) != 2:
                continue
            fixture_id = raw.get("fixtureId")
            competition = str(first.get("competition_name") or "")
            groups.append({
                "source": source,
                "provider_fixture_id": provider_id,
                "provider_numeric_id": str(fixture_id) if fixture_id is not None else None,
                "competition": f"Angleterre · {competition}" if competition else "",
                "home_team": teams[0],
                "away_team": teams[1],
                "kickoff": first.get("fixture_date"),
                "home_score": None,
                "away_score": None,
                "evidence": {
                    "provider": "KickoffAPI",
                    "fixtureId": fixture_id,
                    "team_labels": teams,
                },
            })
    return groups


def _canonical_records(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for table, kind in (("matches", "match"), ("historical_matches", "history")):
        for row in conn.execute(
            f"SELECT id, competition, home_team, away_team, kickoff, home_score, away_score FROM {table}"
        ):
            record = dict(row)
            record["kind"] = kind
            record["fixture_key"] = fixture_key(record)
            records.append(record)
    return records


def import_fpl_fixtures(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> dict[str, Any]:
    """Promeut les fixtures FPL terminées absentes de l'historique.

    Le score et les équipes proviennent du JSON FPL déjà stocké. Aucun match
    futur, incomplet ou divergent n'est créé. L'identifiant canonique est
    stable et préfixé `fpl:` afin de ne pas usurper un identifiant fournisseur.
    """
    ensure_recovery_tables(conn)
    stamp = _now(now).isoformat()
    reference = _now(now)
    records = _canonical_records(conn)
    index: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        ident = fixture_identity(record)
        if ident is not None:
            index[ident].append(record)

    counts = Counter()
    imported: list[dict[str, Any]] = []
    for group in _provider_groups(conn):
        if group["source"] != "fpl":
            continue
        kickoff = parse_datetime(group.get("kickoff"))
        if kickoff is None or kickoff >= reference:
            counts["future_or_undated"] += 1
            continue
        if group.get("home_score") is None or group.get("away_score") is None:
            counts["incomplete_score"] += 1
            continue
        ident = fixture_identity(group)
        if ident is None:
            counts["invalid_identity"] += 1
            continue
        candidates = index.get(ident, [])
        if candidates:
            same = [row for row in candidates
                    if row.get("home_score") is not None
                    and int(row["home_score"]) == group["home_score"]
                    and int(row["away_score"]) == group["away_score"]]
            if same:
                counts["already_present"] += 1
            else:
                counts["score_conflict"] += 1
            continue
        canonical_id = f"fpl:{str(group['provider_fixture_id']).split(':')[-1]}"
        conn.execute(
            "INSERT OR IGNORE INTO historical_matches"
            "(id, competition, home_team, away_team, kickoff, home_score, away_score, "
            "data_source, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (canonical_id, group["competition"], group["home_team"], group["away_team"],
             kickoff.isoformat(), group["home_score"], group["away_score"], "fpl", stamp),
        )
        record = {
            "id": canonical_id, "competition": group["competition"],
            "home_team": group["home_team"], "away_team": group["away_team"],
            "kickoff": kickoff.isoformat(), "home_score": group["home_score"],
            "away_score": group["away_score"], "kind": "history",
        }
        record["fixture_key"] = fixture_key(record)
        index[ident].append(record)
        imported.append(record)
        counts["inserted"] += 1
    conn.commit()
    return {"inserted": counts["inserted"], "counts": dict(counts), "records": imported}


def map_provider_fixtures(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> dict[str, Any]:
    """Construit la correspondance fournisseur → fixture canonique."""
    ensure_recovery_tables(conn)
    stamp = _now(now).isoformat()
    records = _canonical_records(conn)
    by_identity: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        ident = fixture_identity(record)
        if ident is not None:
            by_identity[ident].append(record)

    counts = Counter()
    for group in _provider_groups(conn):
        source = group["source"]
        provider_id = group["provider_fixture_id"]
        canonical = None
        status = "unresolved"
        evidence = dict(group["evidence"])
        candidates = by_identity.get(fixture_identity(group) or ("", "", "", ""), [])

        # Un identifiant numérique KickoffAPI peut être le fixtureId
        # API-Football déjà présent dans l'historique. On ne l'utilise que
        # lorsque le nombre est identique et que les équipes concordent.
        numeric = group.get("provider_numeric_id")
        if numeric:
            id_candidates = [row for row in records
                             if str(row["id"]).endswith(f":{numeric}")
                             or str(row["id"]) == str(numeric)]
            if len(id_candidates) == 1:
                candidate = id_candidates[0]
                if fixture_identity(candidate) == fixture_identity(group):
                    canonical = candidate
                    status = "confirmed"
                    evidence["match"] = "fixtureId identique et identité concordante"
                else:
                    # Le fournisseur peut inverser domicile/extérieur tout en
                    # conservant le même fixtureId. L'identifiant exact reste
                    # la preuve forte ; on exige en plus la même paire
                    # d'équipes normalisées et un horaire proche.
                    candidate_fixture = fixture_identity(candidate)
                    group_fixture = fixture_identity(group)
                    provider_kickoff = parse_datetime(group.get("kickoff"))
                    candidate_kickoff = parse_datetime(candidate.get("kickoff"))
                    same_pair = bool(
                        candidate_fixture and group_fixture
                        and candidate_fixture[0] == group_fixture[0]
                        and {candidate_fixture[2], candidate_fixture[3]}
                        == {group_fixture[2], group_fixture[3]}
                    )
                    nearby = bool(
                        provider_kickoff and candidate_kickoff
                        and abs((provider_kickoff - candidate_kickoff).total_seconds()) <= 36 * 3600
                    )
                    score_ok = (
                        group.get("home_score") is None
                        or (
                            candidate.get("home_score") is not None
                            and int(candidate["home_score"]) == group["home_score"]
                            and int(candidate["away_score"]) == group["away_score"]
                        )
                    )
                    if same_pair and nearby and score_ok:
                        canonical = candidate
                        status = "confirmed"
                        evidence["match"] = (
                            "fixtureId identique, équipes inversées mais paire concordante "
                            "et horaire proche"
                        )

        if canonical is None and len(candidates) == 1:
            candidate = candidates[0]
            kickoff = parse_datetime(group.get("kickoff"))
            candidate_kickoff = parse_datetime(candidate.get("kickoff"))
            same_time = bool(
                kickoff and candidate_kickoff
                and abs((kickoff - candidate_kickoff).total_seconds()) <= 300
            )
            same_score = (
                group.get("home_score") is None
                or (
                    candidate.get("home_score") is not None
                    and int(candidate["home_score"]) == group["home_score"]
                    and int(candidate["away_score"]) == group["away_score"]
                )
            )
            if same_time and same_score:
                canonical = candidate
                status = "confirmed"
                evidence["match"] = "identité unique + horaire exact + score concordant"
            elif same_score and kickoff and candidate_kickoff and abs(
                (kickoff - candidate_kickoff).total_seconds()
            ) <= 36 * 3600:
                canonical = candidate
                status = "probable"
                evidence["match"] = "identité unique + score concordant, horaire à confirmer"
        if canonical is None and len(candidates) > 1:
            scored = [row for row in candidates
                      if row.get("home_score") is not None
                      and row.get("away_score") is not None]
            same_score = bool(scored) and all(
                int(row["home_score"]) == int(scored[0]["home_score"])
                and int(row["away_score"]) == int(scored[0]["away_score"])
                for row in scored
            )
            provider_score_matches = (
                group.get("home_score") is None
                or (
                    same_score
                    and int(scored[0]["home_score"]) == group["home_score"]
                    and int(scored[0]["away_score"]) == group["away_score"]
                )
            )
            if same_score and provider_score_matches and len(scored) == len(candidates):
                # Doublons exacts de la base : même identité et même score.
                # On privilégie la fixture vivante `matches`, puis l'historique,
                # sans fusionner ni supprimer les autres lignes.
                canonical = sorted(
                    candidates,
                    key=lambda row: (0 if row.get("kind") == "match" else 1,
                                     str(row.get("id"))),
                )[0]
                status = "confirmed"
                evidence["match"] = "doublons canoniques de score identique ; fixture maître choisie"
            else:
                evidence["match"] = "plusieurs fixtures canoniques pour la même identité"

        conn.execute(
            "INSERT INTO matchiq_provider_fixtures"
            "(source, provider_fixture_id, competition, home_team, away_team, kickoff, "
            "home_score, away_score, canonical_id, canonical_kind, link_status, "
            "evidence, observed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source, provider_fixture_id) DO UPDATE SET "
            "competition=excluded.competition, home_team=excluded.home_team, "
            "away_team=excluded.away_team, kickoff=excluded.kickoff, "
            "home_score=excluded.home_score, away_score=excluded.away_score, "
            "canonical_id=excluded.canonical_id, canonical_kind=excluded.canonical_kind, "
            "link_status=excluded.link_status, evidence=excluded.evidence, "
            "observed_at=excluded.observed_at",
            (
                source, provider_id, group.get("competition"), group.get("home_team"),
                group.get("away_team"), group.get("kickoff"), group.get("home_score"),
                group.get("away_score"), canonical.get("id") if canonical else None,
                canonical.get("kind") if canonical else None, status,
                json.dumps(evidence, ensure_ascii=False, sort_keys=True), stamp,
            ),
        )
        counts[status] += 1
    conn.commit()
    return {"fixtures": sum(counts.values()), "statuses": dict(counts)}


def link_player_statistics(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    import_provider_fixtures: bool = True,
) -> dict[str, Any]:
    """Trois niveaux de liaison, sans modifier les statistiques source.

    La fixture fournisseur est d'abord mappée à une fixture canonique par
    identifiant puis par identité complète (famille, jour, équipes, horaire,
    score). Une simple correspondance date + équipe reste `probable`.
    """
    ensure_recovery_tables(conn)
    if import_provider_fixtures:
        import_fpl_fixtures(conn, now=now)
    mapping = map_provider_fixtures(conn, now=now)
    stamp = _now(now).isoformat()
    records = _canonical_records(conn)
    exact = {record["fixture_key"]: record for record in records}
    by_team_day: dict[tuple[str, str], list[str]] = defaultdict(list)
    for record in records:
        day = str(record.get("kickoff") or "")[:10]
        for side in ("home_team", "away_team"):
            team = normalize_team(record.get(side), record.get("competition"))
            if team:
                by_team_day[(day, team)].append(record["fixture_key"])

    provider_map = {
        (row["source"], row["provider_fixture_id"]): dict(row)
        for row in conn.execute(
            "SELECT source, provider_fixture_id, canonical_id, link_status, evidence "
            "FROM matchiq_provider_fixtures"
        )
    }
    stats = [dict(row) for row in conn.execute(
        "SELECT source, player_key, team_name, competition_name, fixture_date, "
        "fixture_key, fixture_external_id FROM player_match_stats"
    )]
    counts = Counter()
    for row in stats:
        provider = provider_map.get((row["source"], row["fixture_external_id"]))
        status, target, evidence = "unresolved", None, "aucune correspondance unique"
        if provider and provider.get("link_status") == "confirmed":
            status = "confirmed"
            target = provider.get("canonical_id")
            # La table stocke l'identifiant canonique ; la clé de journal est
            # recalculée depuis la fixture pour rester compatible avec 3.0.
            canonical = next((item for item in records
                              if item.get("id") == target), None)
            if canonical:
                target = canonical["fixture_key"]
            evidence = "fixture fournisseur mappée sans ambiguïté"
        elif provider and provider.get("link_status") == "probable":
            status = "probable"
            target = provider.get("canonical_id")
            evidence = "fixture fournisseur probable, horaire ou score à confirmer"
        elif row["fixture_key"] in exact:
            status, target, evidence = "confirmed", row["fixture_key"], "fixture_key identique à l'historique"
        else:
            day = str(row["fixture_date"] or "")[:10]
            team = normalize_team(row["team_name"], row["competition_name"])
            candidates = sorted(set(by_team_day.get((day, team), [])))
            if len(candidates) == 1:
                status, target, evidence = "probable", candidates[0], "même jour et même équipe (probable)"
        counts[status] += 1
        conn.execute(
            "INSERT INTO matchiq_player_match_links"
            "(source, player_key, fixture_date, team_name, fixture_external_id, "
            "link_status, historical_fixture_key, evidence, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source, player_key, fixture_date, team_name) DO UPDATE SET "
            "fixture_external_id=excluded.fixture_external_id, "
            "link_status=excluded.link_status, "
            "historical_fixture_key=excluded.historical_fixture_key, "
            "evidence=excluded.evidence, created_at=excluded.created_at",
            (
                row["source"], row["player_key"], str(row["fixture_date"] or ""),
                str(row["team_name"] or ""), row["fixture_external_id"],
                status, target, evidence, stamp,
            ),
        )
    conn.commit()
    return {
        "rows": len(stats),
        "statuses": dict(counts),
        "provider_mapping": mapping,
    }


def _team_slug(name: str) -> str:
    import unicodedata

    normalized = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")


def _canonical_team_id(conn: sqlite3.Connection, name: str) -> str:
    slug = _team_slug(name)
    row = conn.execute(
        "SELECT canonical_team_id FROM players WHERE canonical_team_id IS NOT NULL "
        "AND lower(canonical_team_id) LIKE ? LIMIT 1", (f"%:{slug}",),
    ).fetchone()
    return row[0] if row else f"team:{slug}"


def _resolve_player_key(conn: sqlite3.Connection, player: dict[str, Any], team_id: str) -> str:
    provider_id = str(player.get("id") or "")
    if provider_id:
        try:
            row = conn.execute(
                "SELECT player_key FROM player_external_ids WHERE source='api-football' AND external_id=? LIMIT 1",
                (provider_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row:
            return str(row[0])
    name = str(player.get("name") or "")
    surname = name.split()[-1] if name.split() else name
    if surname:
        rows = conn.execute(
            "SELECT DISTINCT player_key FROM players WHERE canonical_team_id=? "
            "AND lower(display_name) LIKE ? LIMIT 2", (team_id, f"%{surname.lower()}%"),
        ).fetchall()
        if len(rows) == 1:
            return str(rows[0][0])
    return f"api-football:{provider_id}" if provider_id else f"api-football:name:{_team_slug(name)}"


def store_availability_events(
    conn: sqlite3.Connection,
    match: dict[str, Any],
    injuries: Iterable[dict[str, Any]],
    *,
    observed_at: datetime | None = None,
) -> dict[str, int]:
    """Enregistre des absences sourcées, sans déduire au-delà du fournisseur."""
    observed = _now(observed_at).isoformat()
    start = str(match.get("kickoff") or observed)[:10]
    counts = Counter()
    for item in injuries:
        player = item.get("player") or {}
        team = (item.get("team") or {}).get("name") or ""
        team_id = _canonical_team_id(conn, team)
        player_key = _resolve_player_key(conn, player, team_id)
        reason = str(player.get("reason") or "").strip()
        event_type = "suspension" if "red card" in reason.lower() else "injury"
        existing = conn.execute(
            "SELECT event_id FROM availability_events WHERE player_key=? AND source='API-Football' "
            "AND start_date=? AND event_type=?", (player_key, start, event_type),
        ).fetchone()
        status_value = "suspended" if event_type == "suspension" else "out"
        values = (team_id, event_type, status_value, None if event_type == "suspension" else (reason or None), start, start,
                  "API-Football", 0.9, observed)
        if existing:
            conn.execute(
                "UPDATE availability_events SET team_id=?, event_type=?, status=?, expected_return=?, "
                "start_date=?, end_date=?, source=?, reliability=?, observed_at=? WHERE event_id=?",
                values + (existing[0],),
            )
            counts["updated"] += 1
        else:
            conn.execute(
                "INSERT INTO availability_events(team_id, event_type, status, expected_return, start_date, "
                "end_date, source, reliability, observed_at, player_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
                values + (player_key,),
            )
            counts["inserted"] += 1
    conn.commit()
    return dict(counts)


def store_fixture_lineups(
    conn: sqlite3.Connection,
    match_id: str,
    lineups: Iterable[dict[str, Any]],
    *,
    observed_at: datetime | None = None,
) -> dict[str, int]:
    """Enregistre un XI confirmé uniquement si le fournisseur le publie."""
    observed = _now(observed_at).isoformat()
    counts = Counter()
    for team_block in lineups:
        team_name = (team_block.get("team") or {}).get("name") or ""
        team_id = _canonical_team_id(conn, team_name)
        for starter in team_block.get("startXI") or []:
            player = starter.get("player") or {}
            conn.execute(
                "INSERT OR REPLACE INTO lineups(fixture_id, team_id, player_key, is_starter, position, "
                "source, status, observed_at) VALUES (?,?,?,?,?,?,?,?)",
                (match_id, team_id, _resolve_player_key(conn, player, team_id), 1,
                 player.get("pos"), "API-Football", "confirmed", observed),
            )
            counts["starters"] += 1
        for substitute in team_block.get("substitutes") or []:
            player = substitute.get("player") or {}
            conn.execute(
                "INSERT OR REPLACE INTO lineups(fixture_id, team_id, player_key, is_starter, position, "
                "source, status, observed_at) VALUES (?,?,?,?,?,?,?,?)",
                (match_id, team_id, _resolve_player_key(conn, player, team_id), 0,
                 player.get("pos"), "API-Football", "confirmed", observed),
            )
            counts["substitutes"] += 1
    conn.commit()
    return dict(counts)


def live_predictions_report(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    settle: bool = False,
) -> dict[str, Any]:
    """Rapport individuel des prédictions live et règlement si possible."""
    reference = _now(now)
    groups = [dict(row) for row in conn.execute(
        "SELECT match_id, competition, home_team, away_team, kickoff, COUNT(*) AS markets, "
        "MIN(probability_raw) AS min_probability, MAX(probability_raw) AS max_probability "
        "FROM predictions WHERE is_backtest=0 GROUP BY match_id "
        "ORDER BY kickoff"
    )]
    report = []
    for group in groups:
        kickoff = parse_datetime(group["kickoff"])
        match = conn.execute(
            "SELECT id, home_score, away_score FROM matches WHERE id=?", (group["match_id"],)
        ).fetchone()
        if kickoff and kickoff > reference:
            status = "pending_future"
        elif match is None or match["home_score"] is None or match["away_score"] is None:
            status = "pending_no_result"
        else:
            status = "finished"
        settled = 0
        if settle and status == "finished":
            settled = settle_fixture(
                conn,
                {
                    "id": group["match_id"],
                    "competition": group["competition"],
                    "home_team": group["home_team"],
                    "away_team": group["away_team"],
                    "kickoff": group["kickoff"],
                },
                int(match["home_score"]),
                int(match["away_score"]),
            )
        report.append({
            **group,
            "status": status,
            "home_score": match["home_score"] if match else None,
            "away_score": match["away_score"] if match else None,
            "settled_predictions": settled,
        })
    return {
        "generated_at": reference.isoformat(),
        "matches": len(report),
        "predictions": sum(item["markets"] for item in report),
        "settled": sum(item["settled_predictions"] for item in report),
        "pending_future": sum(1 for item in report if item["status"] == "pending_future"),
        "pending_no_result": sum(1 for item in report if item["status"] == "pending_no_result"),
        "items": report,
    }


def resolution_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_recovery_tables(conn)
    rows = conn.execute(
        "SELECT category, COUNT(*) AS n FROM matchiq_fixture_resolution GROUP BY category "
        "ORDER BY n DESC"
    ).fetchall()
    links = conn.execute(
        "SELECT link_status, COUNT(*) AS n FROM matchiq_player_match_links GROUP BY link_status"
    ).fetchall()
    return {
        "fixture_categories": {row["category"]: row["n"] for row in rows},
        "player_links": {row["link_status"]: row["n"] for row in links},
        "resolution_rows": conn.execute(
            "SELECT COUNT(*) FROM matchiq_fixture_resolution"
        ).fetchone()[0],
    }
