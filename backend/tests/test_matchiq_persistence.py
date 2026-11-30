import json
import sqlite3

import pytest

from backend.app.matchiq_persistence import (
    StaleReconciliationPlanError,
    apply_reconciliation_plan,
)
from backend.app.matchiq_reconciliation import reconcile_collected_matches


def create_database(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE matches (
            id TEXT PRIMARY KEY,
            competition TEXT NOT NULL,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            kickoff TEXT NOT NULL,
            home_score INTEGER,
            away_score INTEGER,
            data_source TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE matchiq_match_sources (
            entity_type TEXT NOT NULL,
            match_id TEXT NOT NULL,
            source TEXT NOT NULL,
            source_label TEXT NOT NULL,
            external_id TEXT NOT NULL,
            source_scope TEXT,
            identifier_kind TEXT NOT NULL,
            registered_at TEXT NOT NULL,
            last_seen_at TEXT,
            record_updated_at TEXT,
            PRIMARY KEY(entity_type, source, external_id),
            UNIQUE(entity_type, match_id, source)
        );

        CREATE TABLE matchiq_match_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            match_id TEXT NOT NULL,
            source TEXT NOT NULL,
            source_label TEXT NOT NULL,
            external_id TEXT NOT NULL,
            field_name TEXT NOT NULL,
            value_json TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            record_updated_at TEXT,
            observation_kind TEXT NOT NULL DEFAULT 'baseline'
        );

        CREATE TABLE matchiq_match_conflicts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            match_id TEXT NOT NULL,
            field_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            details_json TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            resolved_at TEXT,
            resolution_source TEXT,
            resolution_value_json TEXT
        );
    """)
    conn.commit()
    conn.close()


def fixture(source, identifier, **overrides):
    result = {
        "id": identifier,
        "competition": "France · Ligue 1",
        "home_team": "Paris SG",
        "away_team": "Marseille",
        "kickoff": "2026-10-31T19:00:00+00:00",
        "home_score": None,
        "away_score": None,
        "data_source": source,
        "updated_at": "2026-10-31T18:00:00+00:00",
    }
    result.update(overrides)
    return result


def source_link(source, external_id, master_id):
    return {
        "entity_type": "fixture",
        "match_id": master_id,
        "source": source,
        "source_label": source,
        "external_id": external_id,
        "source_scope": None,
        "identifier_kind": "provider_id",
        "registered_at": "2026-10-31T18:00:00+00:00",
        "last_seen_at": "2026-10-31T18:00:00+00:00",
        "record_updated_at": "2026-10-31T18:00:00+00:00",
    }


def load_table(path, table, where=""):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = [
        dict(row)
        for row in conn.execute(f"SELECT * FROM {table} {where}")
    ]
    conn.close()
    return rows


def build_plan(path, incoming, observed_at="2026-10-31T20:00:00+00:00"):
    matches = load_table(path, "matches", "ORDER BY id")
    links = load_table(
        path, "matchiq_match_sources",
        "WHERE entity_type='fixture'",
    )
    observations = load_table(
        path, "matchiq_match_observations",
        "WHERE entity_type='fixture'",
    )
    conflicts = load_table(
        path, "matchiq_match_conflicts",
        "WHERE entity_type='fixture' AND status='open'",
    )

    return reconcile_collected_matches(
        incoming,
        matches,
        links,
        existing_observations=observations,
        existing_conflicts=conflicts,
        observed_at=observed_at,
    )


def counts(path):
    conn = sqlite3.connect(path)
    result = (
        conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0],
        conn.execute(
            "SELECT COUNT(*) FROM matchiq_match_sources"
        ).fetchone()[0],
        conn.execute(
            "SELECT COUNT(*) FROM matchiq_match_observations"
        ).fetchone()[0],
        conn.execute(
            "SELECT COUNT(*) FROM matchiq_match_conflicts"
        ).fetchone()[0],
    )
    conn.close()
    return result


def test_dry_run_is_read_only(tmp_path):
    db = tmp_path / "dryrun.sqlite3"
    create_database(db)

    incoming = [
        fixture("api_football", "api-football:100"),
        fixture("espn", "espn-fra.1-500"),
    ]
    plan = build_plan(db, incoming)

    result = apply_reconciliation_plan(db, plan)

    assert result["status"] == "dry_run_validated"
    assert result["persisted"] is False
    assert result["operations"]["new_matches"] == 1
    assert counts(db) == (0, 0, 0, 0)


def test_apply_new_group_creates_backup_and_persists_atomically(tmp_path):
    db = tmp_path / "apply.sqlite3"
    backup_dir = tmp_path / "backups"
    create_database(db)

    incoming = [
        fixture("espn", "espn-fra.1-500"),
        fixture("api_football", "api-football:100"),
    ]
    plan = build_plan(db, incoming)

    result = apply_reconciliation_plan(
        db,
        plan,
        dry_run=False,
        backup_dir=backup_dir,
    )

    assert result["status"] == "applied"
    assert result["persisted"] is True
    assert result["results"]["matches_inserted"] == 1
    assert result["results"]["source_links_registered"] == 2
    assert result["results"]["observations_inserted"] > 0
    assert result["integrity_check"] == "ok"

    backup = result["backup_path"]
    assert backup
    assert (backup_dir / backup.split("/")[-1]).is_file()

    assert counts(db)[0] == 1
    assert counts(db)[1] == 2

    match = load_table(db, "matches")[0]
    assert match["id"] == "api-football:100"


def test_final_api_score_updates_only_null_master_score(tmp_path):
    db = tmp_path / "score.sqlite3"
    create_database(db)

    master = fixture("api_football", "api-football:100")
    conn = sqlite3.connect(db)
    conn.execute("""
        INSERT INTO matches (
            id, competition, home_team, away_team, kickoff,
            home_score, away_score, data_source, updated_at
        ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?)
    """, (
        master["id"], master["competition"], master["home_team"],
        master["away_team"], master["kickoff"],
        master["data_source"], master["updated_at"],
    ))
    conn.execute("""
        INSERT INTO matchiq_match_sources (
            entity_type, match_id, source, source_label, external_id,
            identifier_kind, registered_at, last_seen_at, record_updated_at
        ) VALUES ('fixture', ?, 'api_football', 'api_football', '100',
                  'provider_id', ?, ?, ?)
    """, (
        master["id"], master["updated_at"],
        master["updated_at"], master["updated_at"],
    ))
    conn.commit()
    conn.close()

    incoming = fixture(
        "api_football",
        "api-football:100",
        home_score=2,
        away_score=1,
        fixture_status="FT",
    )
    plan = build_plan(db, [incoming])

    assert plan["groups"][0]["candidate_updates"] == {
        "home_score": 2,
        "away_score": 1,
    }

    result = apply_reconciliation_plan(
        db, plan, dry_run=False, backup_dir=tmp_path / "backups"
    )

    assert result["results"]["candidate_score_fields_updated"] == 2
    saved = load_table(db, "matches")[0]
    assert (saved["home_score"], saved["away_score"]) == (2, 1)


def test_stale_plan_is_rejected_before_write(tmp_path):
    db = tmp_path / "stale.sqlite3"
    create_database(db)

    plan = build_plan(
        db, [fixture("api_football", "api-football:100")]
    )

    conn = sqlite3.connect(db)
    conn.execute("""
        INSERT INTO matches VALUES (
            'other:1', 'Test', 'A', 'B',
            '2026-11-01T19:00:00+00:00',
            NULL, NULL, 'other', '2026-10-31T18:00:00+00:00'
        )
    """)
    conn.commit()
    conn.close()

    before = counts(db)

    with pytest.raises(StaleReconciliationPlanError):
        apply_reconciliation_plan(
            db,
            plan,
            dry_run=False,
            backup_dir=tmp_path / "backups",
        )

    assert counts(db) == before


def test_transaction_rolls_back_match_when_link_insert_fails(tmp_path):
    db = tmp_path / "rollback.sqlite3"
    create_database(db)

    incoming = [
        fixture("api_football", "api-football:100"),
        fixture("espn", "espn-fra.1-500"),
    ]
    plan = build_plan(db, incoming)

    conn = sqlite3.connect(db)
    conn.execute("""
        CREATE TRIGGER reject_espn_link
        BEFORE INSERT ON matchiq_match_sources
        WHEN NEW.source = 'espn'
        BEGIN
            SELECT RAISE(ABORT, 'test failure');
        END;
    """)
    conn.commit()
    conn.close()

    with pytest.raises(sqlite3.IntegrityError, match="test failure"):
        apply_reconciliation_plan(
            db,
            plan,
            dry_run=False,
            backup_dir=tmp_path / "backups",
        )

    assert counts(db) == (0, 0, 0, 0)


def test_conflicts_are_persisted_without_silent_resolution(tmp_path):
    db = tmp_path / "conflict.sqlite3"
    create_database(db)

    incoming = [
        fixture(
            "api_football",
            "api-football:100",
            home_score=2,
            away_score=0,
            fixture_status="FT",
        ),
        fixture(
            "espn",
            "espn-fra.1-500",
            home_score=1,
            away_score=0,
            espn_status="post",
            espn_completed=True,
        ),
    ]

    plan = build_plan(db, incoming)
    assert plan["summary"]["source_conflicts"] >= 1

    result = apply_reconciliation_plan(
        db, plan, dry_run=False, backup_dir=tmp_path / "backups"
    )

    assert result["results"]["conflicts_inserted"] >= 1

    saved = load_table(
        db,
        "matchiq_match_conflicts",
        "WHERE entity_type='fixture' AND status='open'",
    )
    assert any(row["field_name"] == "home_score" for row in saved)


def test_invalid_ambiguous_plan_cannot_be_persisted(tmp_path):
    db = tmp_path / "invalid.sqlite3"
    create_database(db)

    plan = build_plan(
        db, [fixture("api_football", "api-football:100")]
    )
    plan["ambiguous"] = [{"reason": "test"}]

    before = counts(db)

    from backend.app.matchiq_persistence import InvalidReconciliationPlanError

    with pytest.raises(InvalidReconciliationPlanError):
        apply_reconciliation_plan(db, plan)

    assert counts(db) == before
