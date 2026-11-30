"""Résolution canonique des identités de fixtures historiques (MatchIQ 3.1).

Aucune ligne historique n'est supprimée ou modifiée. Les groupes d'identité
(famille de compétition + jour UTC + équipes normalisées) sont inscrits dans
`matchiq_fixture_identity_resolution` :
- `duplicate_same_score` : même rencontre, même score, sources différentes ;
- `conflict_score_isolated` : même identité mais scores divergents, conservé
  hors de toute agrégation automatique.

La file `entity_resolution_queue` n'est fermée que sur preuve explicite :
deux libellés normalisés différents ne sont pas fusionnés par ressemblance.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Iterable

from backend.app.match_identity import competition_family, normalize_team, parse_datetime

SOURCE_RANK = {
    "football_data_org": 5,
    "api_football": 4,
    "consolidated:espn": 3,
    "consolidated:api_football": 3,
    "espn": 2,
    "openfootball": 1,
}


def ensure_identity_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS matchiq_fixture_identity_resolution (
          group_key TEXT PRIMARY KEY,
          competition_family TEXT NOT NULL,
          fixture_date TEXT NOT NULL,
          normalized_home TEXT NOT NULL,
          normalized_away TEXT NOT NULL,
          status TEXT NOT NULL,
          canonical_id TEXT,
          member_ids_json TEXT NOT NULL,
          scores_json TEXT NOT NULL,
          sources_json TEXT NOT NULL,
          confidence TEXT NOT NULL,
          notes TEXT,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_matchiq_identity_status
          ON matchiq_fixture_identity_resolution(status);
        """
    )
    conn.commit()


def identity_key(row: dict[str, Any]) -> tuple[str, str, str, str] | None:
    kickoff = parse_datetime(row.get("kickoff"))
    family = competition_family(row.get("competition"))
    home = normalize_team(row.get("home_team"), row.get("competition"))
    away = normalize_team(row.get("away_team"), row.get("competition"))
    if kickoff is None or not family or not home or not away or home == away:
        return None
    return (family, kickoff.date().isoformat(), home, away)


def _source_rank(row: dict[str, Any]) -> int:
    source = str(row.get("data_source") or "").casefold()
    for label, rank in SOURCE_RANK.items():
        if source == label.casefold():
            return rank
    return 0


def classify_groups(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = identity_key(row)
        if key is not None:
            groups[key].append(row)
    output = []
    for key, members in groups.items():
        if len(members) < 2:
            continue
        scores = {(int(row["home_score"]), int(row["away_score"])) for row in members}
        ordered = sorted(members, key=lambda row: (-_source_rank(row), str(row.get("id"))))
        canonical = ordered[0] if len(scores) == 1 else None
        output.append({
            "group_key": "|".join(key),
            "competition_family": key[0],
            "fixture_date": key[1],
            "normalized_home": key[2],
            "normalized_away": key[3],
            "status": "duplicate_same_score" if len(scores) == 1 else "conflict_score_isolated",
            "canonical_id": canonical.get("id") if canonical else None,
            "member_ids": [str(row.get("id")) for row in ordered],
            "scores": sorted([list(score) for score in scores]),
            "sources": sorted({str(row.get("data_source") or "?") for row in ordered}),
            "confidence": "high" if len(scores) == 1 else "isolated",
            "notes": (
                "Doublon exact confirmé par identité normalisée et score identique."
                if len(scores) == 1
                else "Scores divergents : aucune ligne choisie, groupe exclu des agrégations."
            ),
        })
    return output


def resolve_fixture_identities(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> dict[str, Any]:
    ensure_identity_tables(conn)
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    rows = [dict(row) for row in conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, "
        "data_source FROM historical_matches "
        "WHERE home_score IS NOT NULL AND away_score IS NOT NULL"
    )]
    groups = classify_groups(rows)
    for group in groups:
        conn.execute(
            "INSERT INTO matchiq_fixture_identity_resolution"
            "(group_key, competition_family, fixture_date, normalized_home, "
            "normalized_away, status, canonical_id, member_ids_json, scores_json, "
            "sources_json, confidence, notes, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(group_key) DO UPDATE SET status=excluded.status, "
            "canonical_id=excluded.canonical_id, member_ids_json=excluded.member_ids_json, "
            "scores_json=excluded.scores_json, sources_json=excluded.sources_json, "
            "confidence=excluded.confidence, notes=excluded.notes, updated_at=excluded.updated_at",
            (
                group["group_key"], group["competition_family"], group["fixture_date"],
                group["normalized_home"], group["normalized_away"], group["status"],
                group["canonical_id"], json.dumps(group["member_ids"]),
                json.dumps(group["scores"]), json.dumps(group["sources"]),
                group["confidence"], group["notes"], stamp, stamp,
            ),
        )
    conn.commit()
    counts = defaultdict(int)
    for group in groups:
        counts[group["status"]] += 1
    return {"groups": len(groups), "statuses": dict(counts)}


def resolve_entity_queue(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> dict[str, Any]:
    """Ferme seulement les entrées prouvées ; laisse les autres ouvertes."""
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    counts = defaultdict(int)
    rows = [dict(row) for row in conn.execute(
        "SELECT * FROM entity_resolution_queue WHERE status='open'"
    )]
    for row in rows:
        label = str(row.get("raw_label") or "")
        if row.get("reason") == "same_or_missing_team" and "|" in label:
            left, right = [part.strip() for part in label.split("|", 1)]
            if left and right and normalize_team(left) != normalize_team(right):
                conn.execute(
                    "UPDATE entity_resolution_queue SET status='resolved', resolved_at=?, "
                    "resolved_by='matchiq-v3.1-identity', candidate_id='distinct_clubs', "
                    "reason=reason || ':distinct_normalized_names' WHERE queue_id=?",
                    (stamp, row["queue_id"]),
                )
                counts["distinct_clubs"] += 1
                continue
        if row.get("reason") == "membership_team_unresolved":
            key = normalize_team(label) or label.casefold()
            candidates = conn.execute(
                "SELECT team_id FROM team_aliases WHERE raw_label=? OR alias_key=? "
                "UNION SELECT team_id FROM teams WHERE canonical_name=? LIMIT 2",
                (label, key, label),
            ).fetchall()
            ids = {str(item[0]) for item in candidates if item and item[0]}
            if len(ids) == 1:
                conn.execute(
                    "UPDATE entity_resolution_queue SET status='resolved', resolved_at=?, "
                    "resolved_by='matchiq-v3.1-identity', candidate_id=? WHERE queue_id=?",
                    (stamp, next(iter(ids)), row["queue_id"]),
                )
                counts["membership_resolved"] += 1
                continue
        counts["left_open"] += 1
    conn.commit()
    return {"examined": len(rows), **dict(counts)}


def identity_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure_identity_tables(conn)
    statuses = {
        row["status"]: row["n"]
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM matchiq_fixture_identity_resolution "
            "GROUP BY status"
        )
    }
    queue = {
        row["status"]: row["n"]
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM entity_resolution_queue GROUP BY status"
        )
    }
    return {"fixture_groups": statuses, "queue": queue}
