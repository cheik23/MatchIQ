"""Cohérence des KPI de couverture (backend ↔ table persistée).

Garantit qu'un même indicateur ne compte pas des populations différentes :
`coverage_report` doit refléter exactement `match_analysis_context`, et la
somme des modes doit égaler le total. Les contextes recalculés à la demande
(analyse de fusion) ne sont jamais additionnés à ces compteurs.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from backend.app.v2.unified_context import (
    MODE_COLLECTIVE,
    MODE_INDIVIDUAL,
    MODE_INSUFFICIENT,
    coverage_report,
)


DDL = """
CREATE TABLE players (player_key TEXT PRIMARY KEY, canonical_team_id TEXT);
CREATE TABLE lineups (fixture_id TEXT, team_id TEXT, player_key TEXT, is_starter INTEGER, status TEXT, observed_at TEXT);
CREATE TABLE availability_events (event_id TEXT, player_key TEXT, team_id TEXT, event_type TEXT, status TEXT, expected_return TEXT, start_date TEXT, end_date TEXT, source TEXT, reliability REAL, observed_at TEXT);
CREATE TABLE predictions (prediction_id TEXT PRIMARY KEY, is_backtest INTEGER);
CREATE TABLE prediction_outcomes (prediction_id TEXT, settled INTEGER);
CREATE TABLE match_analysis_context (
  fixture_key TEXT PRIMARY KEY, match_id TEXT, competition TEXT, as_of TEXT, mode TEXT,
  inputs_hash TEXT, home_lambda REAL, away_lambda REAL, payload TEXT, coverage_json TEXT,
  model_version TEXT, created_at TEXT
);
"""


def _db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(DDL)
    return conn


def _insert_context(conn, key, mode, created_at, fusion_active=None):
    payload = {}
    if fusion_active is not None:
        payload = {"fusion": {"active": fusion_active}}
    conn.execute(
        "INSERT INTO match_analysis_context (fixture_key, match_id, competition, as_of, mode,"
        " inputs_hash, home_lambda, away_lambda, payload, coverage_json, model_version, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (key, key, "Test", "2026-12-01T20:00:00+00:00", mode, "h", 1.5, 1.2,
         json.dumps(payload), "{}", "fusion-v2.1", created_at),
    )


def test_total_equals_sum_of_modes():
    conn = _db()
    _insert_context(conn, "a", MODE_INDIVIDUAL, "2026-11-29T10:00:00+00:00", True)
    _insert_context(conn, "b", MODE_COLLECTIVE, "2026-11-29T11:00:00+00:00")
    _insert_context(conn, "c", MODE_INSUFFICIENT, "2026-11-29T12:00:00+00:00")
    report = coverage_report(conn)
    assert report["contexts"] == 3
    assert report["contexts"] == (
        report["contexts_individual"]
        + report["contexts_collective"]
        + report["contexts_insufficient"]
    )
    assert report["contexts_individual"] == 1
    assert report["contexts_collective"] == 1
    assert report["contexts_insufficient"] == 1
    assert report["fusion_active"] == 1


def test_counts_match_persisted_rows_exactly():
    conn = _db()
    for index in range(4):
        _insert_context(conn, f"m{index}", MODE_COLLECTIVE, f"2026-11-29T1{index}:00:00+00:00")
    _insert_context(conn, "ind", MODE_INDIVIDUAL, "2026-11-29T17:00:00+00:00", False)
    rows = dict(
        conn.execute("SELECT mode, COUNT(*) FROM match_analysis_context GROUP BY mode").fetchall()
    )
    report = coverage_report(conn)
    assert report["modes"][MODE_COLLECTIVE] == rows[MODE_COLLECTIVE]
    assert report["modes"][MODE_INDIVIDUAL] == rows[MODE_INDIVIDUAL]
    assert report["contexts"] == sum(rows.values())
    # Fusion explicitement inactive : le contexte est individuel mais non actif.
    assert report["fusion_active"] == 0


def test_empty_table_reports_zero_modes_not_missing_keys():
    conn = _db()
    report = coverage_report(conn)
    assert report["contexts"] == 0
    for mode in (MODE_INDIVIDUAL, MODE_COLLECTIVE, MODE_INSUFFICIENT):
        assert report["modes"][mode] == 0
    assert report["latest_created_at"] is None


def test_latest_created_at_is_max_not_min():
    conn = _db()
    _insert_context(conn, "old", MODE_COLLECTIVE, "2026-11-28T01:00:00+00:00")
    _insert_context(conn, "new", MODE_COLLECTIVE, "2026-11-29T22:00:00+00:00")
    report = coverage_report(conn)
    assert report["latest_created_at"] == "2026-11-29T22:00:00+00:00"


def test_corrupt_payload_does_not_break_fusion_count():
    conn = _db()
    conn.execute(
        "INSERT INTO match_analysis_context (fixture_key, mode, payload, created_at)"
        " VALUES ('broken', ?, 'not-json', '2026-11-29T10:00:00+00:00')",
        (MODE_INDIVIDUAL,),
    )
    report = coverage_report(conn)
    assert report["contexts_individual"] == 1
    assert report["fusion_active"] == 0  # payload illisible : jamais compté comme actif
