"""Actualisation : consolidation locale, fraîcheur, verrou, idempotence."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.app.v2.db import connect
from backend.app.v2.refresh import (
    JOB_MIN_INTERVAL_HOURS,
    _acquire_lock,
    _release_lock,
    backfill_history_ids,
    run_refresh,
    staleness,
)


def _db(tmp_path):
    from backend.app.main import create_app

    db = tmp_path / "refresh.sqlite3"
    create_app(db)
    return db


def test_results_consolidation_is_idempotent_and_keeps_finished_only(tmp_path):
    db = _db(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO matches(id, competition, home_team, away_team, kickoff, home_score, "
            "away_score, data_source, updated_at) VALUES ('R1','Test League','A','B',?,2,1,'test',?)",
            ((datetime.now(timezone.utc) - timedelta(days=3)).isoformat(), now),
        )
        conn.execute(
            "INSERT INTO matches(id, competition, home_team, away_team, kickoff, home_score, "
            "away_score, data_source, updated_at) VALUES ('R2','Test League','C','D',?,NULL,NULL,'test',?)",
            ((datetime.now(timezone.utc) + timedelta(days=2)).isoformat(), now),
        )
        conn.commit()

        first = run_refresh(conn, jobs=["results"])
        assert first["jobs"]["results"]["added"] == 1
        # Deuxième passage forcé : la donnée est déjà là, rien n'est dupliqué.
        second = run_refresh(conn, jobs=["results"], force=True)
        assert second["jobs"]["results"]["added"] == 0

        rows = conn.execute(
            "SELECT competition, home_team, away_team, home_score, away_score, id "
            "FROM historical_matches WHERE competition='Test League'"
        ).fetchall()
        assert len(rows) == 1
        assert tuple(rows[0])[:5] == ("Test League", "A", "B", 2, 1)
        assert rows[0]["id"].startswith("consolidated:")


def test_legacy_null_ids_are_repaired_without_duplication(tmp_path):
    db = _db(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO matches(id, competition, home_team, away_team, kickoff, home_score, "
            "away_score, data_source, updated_at) VALUES ('R3','Null League','A','B',?,2,1,'test',?)",
            ((datetime.now(timezone.utc) - timedelta(days=3)).isoformat(), now),
        )
        conn.commit()
        run_refresh(conn, jobs=["results"], force=True)

        # Reproduit l'état laissé par l'ancien code (clé primaire TEXT NULL).
        conn.execute("UPDATE historical_matches SET id=NULL WHERE competition='Null League'")
        conn.commit()
        assert conn.execute(
            "SELECT COUNT(*) FROM historical_matches WHERE id IS NULL"
        ).fetchone()[0] == 1

        repaired = backfill_history_ids(conn)
        assert repaired == {"missing": 1, "fixed": 1}
        assert conn.execute(
            "SELECT COUNT(*) FROM historical_matches WHERE id IS NULL"
        ).fetchone()[0] == 0
        # Idempotent et sans doublon.
        assert backfill_history_ids(conn) == {"missing": 0, "fixed": 0}
        again = run_refresh(conn, jobs=["results"], force=True)
        assert again["jobs"]["results"]["added"] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM historical_matches WHERE competition='Null League'"
        ).fetchone()[0] == 1


def test_dry_run_writes_nothing(tmp_path):
    db = _db(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO matches(id, competition, home_team, away_team, kickoff, home_score, "
            "away_score, data_source, updated_at) VALUES ('D1','Dry League','A','B',?,1,0,'test',?)",
            ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), now),
        )
        conn.commit()
        outcome = run_refresh(conn, jobs=["results"], dry_run=True)
        assert outcome["jobs"]["results"]["added"] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM historical_matches WHERE competition='Dry League'"
        ).fetchone()[0] == 0


def test_fresh_data_is_skipped_and_stale_data_is_refreshed(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        run_refresh(conn, jobs=["results"], force=True)
        status = staleness(conn)
        assert status["results"]["stale"] is False
        assert status["results"]["last_success"]

        again = run_refresh(conn, jobs=["results"])
        assert again.get("skipped_reason") == "all_fresh"

        later = datetime.now(timezone.utc) + timedelta(hours=JOB_MIN_INTERVAL_HOURS["results"] + 1)
        status_later = staleness(conn, now=later)
        assert status_later["results"]["stale"] is True
        forced = run_refresh(conn, jobs=["results"], now=later)
        assert "results" in forced["jobs"]


def test_concurrent_run_is_refused_by_lock(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        assert _acquire_lock(conn, datetime.now(timezone.utc)) is True
        blocked = run_refresh(conn, jobs=["results"], force=True)
        assert blocked.get("skipped_reason") == "locked"
        _release_lock(conn)
        allowed = run_refresh(conn, jobs=["results"], force=True)
        assert "results" in allowed["jobs"]


def test_unknown_job_is_reported_without_crashing(tmp_path):
    db = _db(tmp_path)
    with connect(db) as conn:
        outcome = run_refresh(conn, jobs=["does_not_exist"], force=True)
        assert outcome["jobs"]["does_not_exist"]["status"] == "error"
