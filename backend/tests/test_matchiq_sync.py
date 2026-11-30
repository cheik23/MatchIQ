import sqlite3
from datetime import date

import pytest

from backend.app.matchiq_orchestrator import (
    SourceAdapter,
    collect_from_adapters,
)

from backend.app.matchiq_sync import (
    CollectionNotPersistableError,
    PartialCollectionApprovalRequired,
    SyncPreparationError,
    apply_sync_plan,
    build_sync_plan_from_collection,
    prepare_upcoming_sync_preview,
)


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


def counts(path):
    conn = sqlite3.connect(path)
    result = tuple(
        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "matches",
            "matchiq_match_sources",
            "matchiq_match_observations",
            "matchiq_match_conflicts",
        )
    )
    conn.close()
    return result


def api_fixture():
    return {
        "id": "api-football:501",
        "competition": "France · Ligue 1",
        "home_team": "Paris SG",
        "away_team": "Marseille",
        "kickoff": "2026-11-01T19:00:00+00:00",
        "home_score": None,
        "away_score": None,
        "data_source": "api_football",
        "updated_at": "2026-10-31T21:00:00+00:00",
    }


def collection(status="ok", items=None):
    items = [api_fixture()] if items is None and status in {"ok", "partial"} else (items or [])
    source_status = "success" if status == "ok" else status

    return {
        "status": status,
        "window_start": "2026-10-31",
        "window_end": "2026-11-29",
        "records_collected": len(items),
        "sources_requested": 1,
        "sources_with_data": 1 if items else 0,
        "sources_failed": 1 if status == "partial" else 0,
        "sources_skipped": 0,
        "items": items,
        "sources": {
            "api_football": {
                "status": source_status,
                "records_found": len(items),
                "items": items,
                "failures": (
                    ["Une autre compétition est indisponible."]
                    if status == "partial" else []
                ),
                "metrics": {},
            }
        },
        "persisted": False,
    }


def test_build_preview_does_not_write_to_database(tmp_path):
    db = tmp_path / "sync-preview.sqlite3"
    create_database(db)
    before = counts(db)

    plan = build_sync_plan_from_collection(
        db,
        collection(),
        observed_at="2026-10-31T21:30:00+00:00",
    )

    assert plan["sync_metadata"]["status"] == "ok"
    assert plan["summary"]["new_groups"] == 1
    assert plan["persisted"] is False
    assert plan["state_fingerprint"]
    assert counts(db) == before


def test_preview_can_be_validated_in_dry_run(tmp_path):
    db = tmp_path / "sync-dry.sqlite3"
    create_database(db)

    plan = build_sync_plan_from_collection(db, collection())
    result = apply_sync_plan(db, plan)

    assert result["status"] == "dry_run_validated"
    assert result["persisted"] is False
    assert result["collection"]["status"] == "ok"
    assert counts(db) == (0, 0, 0, 0)


def test_partial_collection_requires_explicit_approval_for_write(tmp_path):
    db = tmp_path / "sync-partial.sqlite3"
    create_database(db)

    plan = build_sync_plan_from_collection(
        db,
        collection("partial"),
    )

    # La validation à blanc reste autorisée.
    dry_run = apply_sync_plan(db, plan)
    assert dry_run["status"] == "dry_run_validated"

    with pytest.raises(PartialCollectionApprovalRequired):
        apply_sync_plan(
            db,
            plan,
            dry_run=False,
            backup_dir=tmp_path / "backups",
        )

    assert counts(db) == (0, 0, 0, 0)


def test_partial_collection_can_be_applied_with_explicit_approval(tmp_path):
    db = tmp_path / "sync-partial-approved.sqlite3"
    create_database(db)

    plan = build_sync_plan_from_collection(
        db,
        collection("partial"),
    )

    result = apply_sync_plan(
        db,
        plan,
        dry_run=False,
        allow_partial=True,
        backup_dir=tmp_path / "backups",
    )

    assert result["status"] == "applied"
    assert result["persisted"] is True
    assert result["collection"]["status"] == "partial"
    assert counts(db)[0] == 1


@pytest.mark.parametrize("status", ["error", "no_data"])
def test_error_or_empty_collection_cannot_be_persisted(tmp_path, status):
    db = tmp_path / f"sync-{status}.sqlite3"
    create_database(db)

    plan = build_sync_plan_from_collection(
        db,
        collection(status),
    )

    with pytest.raises(CollectionNotPersistableError):
        apply_sync_plan(
            db,
            plan,
            dry_run=False,
            allow_partial=True,
            backup_dir=tmp_path / "backups",
        )

    assert counts(db) == (0, 0, 0, 0)


def test_unknown_collection_status_is_rejected(tmp_path):
    db = tmp_path / "sync-unknown.sqlite3"
    create_database(db)

    with pytest.raises(SyncPreparationError):
        build_sync_plan_from_collection(
            db,
            collection("unexpected"),
        )


def test_collection_inconsistent_with_its_item_count_is_rejected(tmp_path):
    db = tmp_path / "sync-count.sqlite3"
    create_database(db)

    payload = collection()
    payload["records_collected"] = 99

    # Le compteur annoncé par la source n'est pas utilisé comme vérité.
    # Le nombre réel des items doit gouverner le plan.
    plan = build_sync_plan_from_collection(db, payload)

    assert plan["sync_metadata"]["records_collected"] == 1
    assert plan["summary"]["new_groups"] == 1


def test_direct_reconciliation_plan_without_collection_metadata_is_rejected(tmp_path):
    db = tmp_path / "sync-unwrapped.sqlite3"
    create_database(db)

    with pytest.raises(SyncPreparationError):
        apply_sync_plan(db, {"groups": []})


def test_end_to_end_with_fake_adapters(tmp_path):
    """Collecte, réconciliation et persistance sans aucun appel réseau."""
    db = tmp_path / "sync-end-to-end.sqlite3"
    create_database(db)
    before = counts(db)

    calls = {"api_football": 0, "espn": 0}

    def fake_api_football():
        calls["api_football"] += 1
        return [api_fixture()]

    def failing_espn():
        calls["espn"] += 1
        raise RuntimeError("Panne simulée du fournisseur ESPN.")

    # 1. Collecte avec deux adaptateurs entièrement simulés.
    collected = collect_from_adapters(
        [
            SourceAdapter(
                name="api_football",
                fetch=fake_api_football,
            ),
            SourceAdapter(
                name="espn",
                fetch=failing_espn,
            ),
        ],
        window_start=date(2026, 11, 1),
        window_end=date(2026, 11, 30),
    )

    assert calls == {"api_football": 1, "espn": 1}
    assert collected["status"] == "partial"
    assert collected["records_collected"] == 1
    assert collected["sources"]["api_football"]["status"] == "success"
    assert collected["sources"]["espn"]["status"] == "error"
    assert collected["persisted"] is False

    # 2. Réconciliation en mémoire.
    plan = build_sync_plan_from_collection(
        db,
        collected,
        observed_at="2026-10-31T21:30:00+00:00",
    )

    assert plan["sync_metadata"]["status"] == "partial"
    assert plan["summary"]["new_groups"] == 1
    assert plan["persisted"] is False
    assert counts(db) == before

    # 3. Simulation à blanc : aucune écriture.
    dry_run = apply_sync_plan(db, plan)

    assert dry_run["status"] == "dry_run_validated"
    assert dry_run["persisted"] is False
    assert counts(db) == before

    # 4. Écriture uniquement après approbation explicite.
    result = apply_sync_plan(
        db,
        plan,
        dry_run=False,
        allow_partial=True,
        backup_dir=tmp_path / "backups",
    )

    assert result["status"] == "applied"
    assert result["persisted"] is True
    assert result["collection"]["status"] == "partial"

    # 5. Vérification des données effectivement enregistrées.
    assert counts(db)[0] == 1
    assert counts(db)[1] == 1

    import sqlite3
    conn = sqlite3.connect(db)
    try:
        match = conn.execute(
            "SELECT competition, home_team, away_team FROM matches"
        ).fetchone()
        source = conn.execute(
            "SELECT source, external_id FROM matchiq_match_sources"
        ).fetchone()
    finally:
        conn.close()

    assert match == ("France · Ligue 1", "Paris SG", "Marseille")
    assert source == ("api_football", "501")



def test_preview_checks_provenance_schema_before_network_collection(tmp_path, monkeypatch):
    db = tmp_path / "missing-provenance.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE matches (id TEXT PRIMARY KEY)")
    conn.commit()
    conn.close()

    calls = {"count": 0}

    def forbidden_network_call(**kwargs):
        calls["count"] += 1
        raise AssertionError("La collecte réseau ne devait pas démarrer.")

    from backend.app import matchiq_orchestrator
    monkeypatch.setattr(
        matchiq_orchestrator,
        "collect_upcoming",
        forbidden_network_call,
    )

    with pytest.raises(SyncPreparationError, match="Tables manquantes"):
        prepare_upcoming_sync_preview(
            db,
            days_ahead=3,
            selected_sources={"espn"},
        )

    assert calls["count"] == 0
