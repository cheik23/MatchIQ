"""Migrations additives MatchIQ 2.0 + backfill du référentiel.

Aucune table existante n'est supprimée, renommée ou réécrite.
`ensure_v2_schema` est idempotent : il peut être appelé à chaque démarrage.
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from typing import Any

from backend.app.v2.db import add_column, table_exists

SCHEMA_VERSION = 1

DDL = """
CREATE TABLE IF NOT EXISTS data_sources (
  source        TEXT PRIMARY KEY,
  kind          TEXT NOT NULL,
  reliability   REAL NOT NULL DEFAULT 0.5,
  is_manual     INTEGER NOT NULL DEFAULT 0,
  licence_note  TEXT,
  enabled       INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS competitions (
  competition_id TEXT PRIMARY KEY,
  family         TEXT NOT NULL UNIQUE,
  display_name   TEXT NOT NULL,
  country        TEXT,
  tier           INTEGER,
  is_cup         INTEGER NOT NULL DEFAULT 0,
  created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS seasons (
  season_id      TEXT PRIMARY KEY,
  competition_id TEXT NOT NULL,
  label          TEXT NOT NULL,
  start_date     TEXT,
  end_date       TEXT,
  UNIQUE(competition_id, label)
);

CREATE TABLE IF NOT EXISTS teams (
  team_id        TEXT PRIMARY KEY,
  canonical_name TEXT NOT NULL,
  country        TEXT,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS team_aliases (
  alias_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  alias_key      TEXT NOT NULL,
  raw_label      TEXT NOT NULL,
  team_id        TEXT NOT NULL,
  competition_id TEXT NOT NULL DEFAULT '',
  evidence       TEXT NOT NULL,
  confidence     REAL NOT NULL DEFAULT 0.5,
  created_at     TEXT NOT NULL,
  UNIQUE(alias_key, competition_id)
);

CREATE TABLE IF NOT EXISTS player_aliases (
  alias_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  alias_key      TEXT NOT NULL,
  raw_label      TEXT NOT NULL,
  player_key     TEXT NOT NULL,
  evidence       TEXT NOT NULL,
  confidence     REAL NOT NULL DEFAULT 0.5,
  created_at     TEXT NOT NULL,
  UNIQUE(alias_key)
);

CREATE TABLE IF NOT EXISTS fixtures (
  fixture_id      TEXT PRIMARY KEY,
  competition_id  TEXT NOT NULL,
  season_id       TEXT,
  home_team_id    TEXT NOT NULL,
  away_team_id    TEXT NOT NULL,
  kickoff_utc     TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'scheduled',
  home_score      INTEGER,
  away_score      INTEGER,
  legacy_match_id TEXT,
  legacy_history_id TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL,
  CHECK(home_team_id <> away_team_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_fixtures_natural
  ON fixtures(competition_id, home_team_id, away_team_id, substr(kickoff_utc,1,10));
CREATE INDEX IF NOT EXISTS ix_fixtures_kickoff ON fixtures(kickoff_utc);

CREATE TABLE IF NOT EXISTS fixture_sources (
  fixture_id        TEXT NOT NULL,
  source            TEXT NOT NULL,
  source_fixture_id TEXT NOT NULL,
  observed_at       TEXT NOT NULL,
  PRIMARY KEY(source, source_fixture_id)
);

CREATE TABLE IF NOT EXISTS lineups (
  fixture_id      TEXT NOT NULL,
  team_id         TEXT NOT NULL,
  player_key      TEXT NOT NULL,
  is_starter      INTEGER NOT NULL DEFAULT 0,
  minutes_played  INTEGER,
  position        TEXT,
  source          TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'confirmed',
  observed_at     TEXT NOT NULL,
  PRIMARY KEY(fixture_id, player_key)
);

CREATE TABLE IF NOT EXISTS availability_events (
  event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
  player_key      TEXT NOT NULL,
  team_id         TEXT NOT NULL,
  event_type      TEXT NOT NULL DEFAULT 'unknown',
  status          TEXT NOT NULL DEFAULT 'unknown',
  expected_return TEXT,
  start_date      TEXT NOT NULL,
  end_date        TEXT,
  source          TEXT NOT NULL,
  reliability     REAL NOT NULL DEFAULT 0.5,
  observed_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_availability_player ON availability_events(player_key, start_date);

CREATE TABLE IF NOT EXISTS player_team_history (
  player_key  TEXT NOT NULL,
  team_id     TEXT NOT NULL,
  from_date   TEXT NOT NULL,
  to_date     TEXT,
  source      TEXT NOT NULL,
  confidence  TEXT NOT NULL DEFAULT 'unverified',
  observed_at TEXT NOT NULL,
  PRIMARY KEY(player_key, team_id, from_date)
);

CREATE TABLE IF NOT EXISTS player_ratings (
  player_key    TEXT NOT NULL,
  as_of         TEXT NOT NULL,
  team_id       TEXT,
  position_group TEXT,
  matches_used  INTEGER NOT NULL DEFAULT 0,
  minutes       INTEGER NOT NULL DEFAULT 0,
  attack_rate   REAL,
  defence_rate  REAL,
  overall_rate  REAL,
  reliability   REAL NOT NULL DEFAULT 0,
  uncertainty   REAL,
  model_version TEXT NOT NULL,
  computed_at   TEXT NOT NULL,
  PRIMARY KEY(player_key, as_of, model_version)
);

CREATE TABLE IF NOT EXISTS team_strength_asof (
  team_id        TEXT NOT NULL,
  competition_id TEXT NOT NULL,
  as_of          TEXT NOT NULL,
  venue          TEXT NOT NULL DEFAULT 'all',
  attack         REAL,
  defence        REAL,
  elo            REAL,
  form_points    REAL,
  form_delta     REAL,
  matches_used   INTEGER NOT NULL DEFAULT 0,
  opponent_strength_mean REAL,
  reliability    REAL NOT NULL DEFAULT 0,
  model_version  TEXT NOT NULL,
  computed_at    TEXT NOT NULL,
  PRIMARY KEY(team_id, competition_id, as_of, venue, model_version)
);

CREATE TABLE IF NOT EXISTS match_analysis_context (
  fixture_key   TEXT PRIMARY KEY,
  match_id      TEXT,
  competition   TEXT,
  as_of         TEXT NOT NULL,
  mode          TEXT NOT NULL,
  inputs_hash   TEXT NOT NULL,
  home_lambda   REAL,
  away_lambda   REAL,
  payload       TEXT NOT NULL,
  coverage_json TEXT NOT NULL,
  model_version TEXT NOT NULL,
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS match_analysis_context_versions (
  version_id    INTEGER PRIMARY KEY AUTOINCREMENT,
  fixture_key   TEXT NOT NULL,
  match_id      TEXT,
  competition   TEXT,
  as_of         TEXT NOT NULL,
  inputs_hash   TEXT NOT NULL,
  payload       TEXT NOT NULL,
  coverage_json TEXT NOT NULL,
  model_version TEXT NOT NULL,
  created_at    TEXT NOT NULL,
  UNIQUE(fixture_key, inputs_hash)
);

CREATE INDEX IF NOT EXISTS idx_context_versions_fixture
  ON match_analysis_context_versions(fixture_key, created_at DESC);

CREATE TABLE IF NOT EXISTS predictions (
  prediction_id   TEXT PRIMARY KEY,
  fixture_key     TEXT NOT NULL,
  match_id        TEXT,
  competition     TEXT,
  home_team       TEXT,
  away_team       TEXT,
  kickoff         TEXT,
  market          TEXT NOT NULL,
  selection       TEXT NOT NULL,
  label           TEXT,
  probability_raw        REAL NOT NULL,
  probability_calibrated REAL,
  probability_low        REAL,
  probability_high       REAL,
  fair_odds       REAL,
  model_name      TEXT NOT NULL,
  model_version   TEXT NOT NULL,
  mode            TEXT,
  data_coverage   REAL,
  inputs_cutoff   TEXT NOT NULL,
  created_at      TEXT NOT NULL,
  is_backtest     INTEGER NOT NULL DEFAULT 0,
  UNIQUE(fixture_key, market, selection, model_version, is_backtest)
);
CREATE INDEX IF NOT EXISTS ix_predictions_match ON predictions(match_id, created_at DESC);

CREATE TABLE IF NOT EXISTS prediction_outcomes (
  prediction_id TEXT PRIMARY KEY,
  fixture_key   TEXT NOT NULL,
  home_score    INTEGER NOT NULL,
  away_score    INTEGER NOT NULL,
  settled       INTEGER NOT NULL,
  brier         REAL,
  log_loss      REAL,
  settled_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calibration_models (
  calibration_id TEXT PRIMARY KEY,
  market         TEXT NOT NULL,
  competition_family TEXT,
  method         TEXT NOT NULL,
  train_end      TEXT NOT NULL,
  eval_start     TEXT NOT NULL,
  eval_end       TEXT NOT NULL,
  sample_train   INTEGER NOT NULL,
  sample_eval    INTEGER NOT NULL,
  brier_raw      REAL,
  brier_calibrated REAL,
  logloss_raw    REAL,
  logloss_calibrated REAL,
  ece_raw        REAL,
  ece_calibrated REAL,
  parameters     TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'candidate',
  created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entity_resolution_queue (
  queue_id     INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_type  TEXT NOT NULL,
  raw_label    TEXT NOT NULL,
  source       TEXT NOT NULL DEFAULT '',
  candidate_id TEXT,
  score        REAL,
  reason       TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'open',
  created_at   TEXT NOT NULL,
  resolved_at  TEXT,
  resolved_by  TEXT,
  UNIQUE(entity_type, raw_label, source, reason)
);

CREATE TABLE IF NOT EXISTS ingestion_runs (
  run_id      TEXT PRIMARY KEY,
  source      TEXT NOT NULL,
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  status      TEXT NOT NULL,
  records_seen INTEGER NOT NULL DEFAULT 0,
  records_accepted INTEGER NOT NULL DEFAULT 0,
  records_rejected INTEGER NOT NULL DEFAULT 0,
  rejection_reasons TEXT,
  api_calls   INTEGER NOT NULL DEFAULT 0
);
"""

DEFAULT_SOURCES = (
    ("openfootball", "results", 0.75, 0, "public domain datasets"),
    ("openfootball_europe", "results", 0.75, 0, "public domain datasets"),
    ("openligadb", "results", 0.85, 0, "open data (Allemagne)"),
    ("api_football", "results", 0.9, 0, "API tier existant"),
    ("football_data_org", "results", 0.9, 0, "API tier existant"),
    ("football_data_co_uk", "results", 0.8, 0, "fichiers publics"),
    ("espn", "results", 0.7, 0, "endpoints publics"),
    ("kickoffapi", "lineups", 0.6, 0, "API tier existant"),
    ("strikerapi", "stats", 0.6, 0, "API tier existant"),
    ("statsbomb", "stats", 0.95, 0, "open data"),
    ("manual_winamax", "odds", 1.0, 1, "saisie manuelle utilisateur"),
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slug(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "unknown"


def normalize_key(value: Any) -> str:
    """Clé d'alias cohérente avec `prediction_engine._text_key`."""
    text = str(value or "").replace("ß", "ss").lower()
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    ignored = {"fc", "cf", "afc", "sc", "sv", "vfb", "ssv", "football", "club", "fk"}
    return " ".join(token for token in text.split() if token not in ignored)


def ensure_v2_schema(conn: sqlite3.Connection) -> dict[str, Any]:
    """Crée les tables manquantes. Retourne un compte-rendu idempotent."""
    created_before = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    conn.executescript(DDL)
    for source, kind, reliability, manual, note in DEFAULT_SOURCES:
        conn.execute(
            "INSERT OR IGNORE INTO data_sources(source, kind, reliability, is_manual, licence_note) "
            "VALUES (?,?,?,?,?)",
            (source, kind, reliability, manual, note),
        )
    created = sorted(
        {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        - created_before
    )
    # Extensions additives sur les tables existantes.
    altered = []
    for column, definition in (
        ("primary_position", "TEXT"),
        ("position_group", "TEXT"),
        ("canonical_team_id", "TEXT"),
        ("availability_status", "TEXT"),
    ):
        if add_column(conn, "players", column, definition):
            altered.append(column)
    for column, definition in (
        ("fixture_key", "TEXT"),
        ("observed_at", "TEXT"),
        ("reliability", "REAL"),
    ):
        if add_column(conn, "player_match_stats", column, definition):
            altered.append(f"player_match_stats.{column}")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS matchiq_v2_schema (version INTEGER PRIMARY KEY, installed_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT OR IGNORE INTO matchiq_v2_schema(version, installed_at) VALUES (?,?)",
        (SCHEMA_VERSION, _now()),
    )
    conn.commit()
    return {"created_tables": created, "altered_columns": altered}


def backfill_registry(conn: sqlite3.Connection, *, limit: int | None = None) -> dict[str, Any]:
    """Peuple compétitions, équipes, alias et fixtures depuis les tables existantes.

    Aucune écriture dans `historical_matches` ni `matches`.
    """
    from backend.app.historical_quality_audit import canonical_team as shared_canonical
    from backend.app.prediction_engine import _competition_family
    from backend.app.v2.team_registry import canonical_key, consolidate_family

    now = _now()
    report = {
        "competitions": 0,
        "teams": 0,
        "aliases": 0,
        "fixtures_inserted": 0,
        "fixtures_skipped_collision": 0,
        "rows_scanned": 0,
    }
    sources = []
    if table_exists(conn, "historical_matches"):
        sources.append(("historical_matches", "h"))
    if table_exists(conn, "matches"):
        sources.append(("matches", "m"))

    # ------------------------------------------------------------------
    # Consolidation des libellés, famille par famille, AVANT toute insertion.
    # ------------------------------------------------------------------
    family_labels: dict[str, set[str]] = {}
    for table, _prefix in sources:
        for side in ("home_team", "away_team"):
            for row in conn.execute(
                f"SELECT DISTINCT competition, {side} AS label FROM {table}"
            ):
                family = _competition_family(row["competition"])
                if family:
                    family_labels.setdefault(family, set()).add(str(row["label"]))

    family_maps: dict[str, dict[str, str]] = {}
    for family, labels in family_labels.items():
        keys = {canonical_key(label, family) for label in labels}
        keys.discard("")
        mapping, ambiguous = consolidate_family(keys)
        label_map: dict[str, str] = {}
        for label in labels:
            key = canonical_key(label, family)
            if not key:
                continue
            key = mapping.get(key, key)
            label_map[label] = key
        family_maps[family] = label_map
        for key, candidates in ambiguous:
            conn.execute(
                "INSERT OR IGNORE INTO entity_resolution_queue"
                "(entity_type, raw_label, source, candidate_id, reason, created_at) "
                "VALUES ('team', ?, '', ?, 'ambiguous_generic_superset', ?)",
                (key, ",".join(candidates), now),
            )

    for table, prefix in sources:
        rows = conn.execute(
            f"SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, data_source "
            f"FROM {table}"
            + (f" LIMIT {int(limit)}" if limit else "")
        ).fetchall()
        for row in rows:
            report["rows_scanned"] += 1
            family = _competition_family(row["competition"])
            if not family:
                continue
            competition_id = family
            if conn.execute(
                "INSERT OR IGNORE INTO competitions(competition_id, family, display_name, created_at) "
                "VALUES (?,?,?,?)",
                (competition_id, family, str(row["competition"] or family), now),
            ).rowcount:
                report["competitions"] += 1

            ids = {}
            for side in ("home_team", "away_team"):
                raw = row[side]
                canonical = shared_canonical(raw, family) or raw
                key = family_maps.get(family, {}).get(str(raw))
                if not key:
                    continue
                team_id = f"{_slug(family)}:{_slug(key)}"
                if conn.execute(
                    "INSERT OR IGNORE INTO teams(team_id, canonical_name, created_at, updated_at) "
                    "VALUES (?,?,?,?)",
                    (team_id, str(canonical).strip(), now, now),
                ).rowcount:
                    report["teams"] += 1
                # Alias contextuel (protection contre les homonymes) + global
                # uniquement si le libellé normalisé est déjà unique.
                alias_key = key
                for scope in (competition_id, ""):
                    if not alias_key:
                        continue
                    if conn.execute(
                        "INSERT OR IGNORE INTO team_aliases(alias_key, raw_label, team_id, "
                        "competition_id, evidence, confidence, created_at) VALUES (?,?,?,?,?,?,?)",
                        (alias_key, str(raw), team_id, scope, "backfill_history", 0.9, now),
                    ).rowcount:
                        report["aliases"] += 1
                ids[side] = team_id

            home_id = ids.get("home_team")
            away_id = ids.get("away_team")
            if not home_id or not away_id or home_id == away_id:
                conn.execute(
                    "INSERT OR IGNORE INTO entity_resolution_queue"
                    "(entity_type, raw_label, source, reason, created_at) VALUES (?,?,?,?,?)",
                    ("team", f"{row['home_team']} | {row['away_team']}", table,
                     "same_or_missing_team", now),
                )
                continue

            kickoff = str(row["kickoff"] or "")
            fixture_id = f"{prefix}:{row['id']}"
            home_score = row["home_score"]
            away_score = row["away_score"]
            status = "finished" if home_score is not None and away_score is not None else "scheduled"
            try:
                inserted = conn.execute(
                    "INSERT OR IGNORE INTO fixtures(fixture_id, competition_id, home_team_id, away_team_id, "
                    "kickoff_utc, status, home_score, away_score, legacy_match_id, legacy_history_id, "
                    "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        fixture_id, competition_id, home_id, away_id, kickoff, status,
                        home_score, away_score,
                        row["id"] if table == "matches" else None,
                        row["id"] if table == "historical_matches" else None,
                        now, now,
                    ),
                ).rowcount
            except sqlite3.IntegrityError:
                inserted = 0
                report["fixtures_skipped_collision"] += 1
            if inserted:
                report["fixtures_inserted"] += 1
                conn.execute(
                    "INSERT OR IGNORE INTO fixture_sources(fixture_id, source, source_fixture_id, observed_at) "
                    "VALUES (?,?,?,?)",
                    (fixture_id, str(row["data_source"] or "unknown"), str(row["id"]), now),
                )
            else:
                report["fixtures_skipped_collision"] += 1
    conn.commit()
    return report


def registry_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "teams", "team_aliases", "competitions", "fixtures",
            "player_aliases", "player_ratings", "team_strength_asof",
            "predictions", "entity_resolution_queue",
        )
        if table_exists(conn, table)
    }
