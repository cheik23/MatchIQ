from copy import deepcopy
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app import matchiq_sync, matchiq_persistence


def fake_plan(status="ok", persistable=True, ambiguous=None):
    match_id = "api_football:501"

    return {
        "entity_type": "fixture",
        "persisted": False,
        "state_fingerprint": "a" * 64,
        "summary": {"new_groups": 1},
        "ambiguous": ambiguous or [],
        "invalid": [],
        "duplicates": [],
        "sync_metadata": {
            "status": status,
            "persistable": persistable,
            "records_collected": 1,
            "sources_requested": 1,
            "sources_with_data": 1,
            "sources_failed": 0,
            "sources_skipped": 0,
            "sources": {},
        },
        "groups": [
            {
                "action": "insert_new",
                "match_id": match_id,
                "merged": {
                    "id": match_id,
                    "competition": "France · Ligue 1",
                    "home_team": "Paris SG",
                    "away_team": "Marseille",
                    "kickoff": "2026-11-01T19:00:00+00:00",
                    "home_score": None,
                    "away_score": None,
                    "data_source": "api_football",
                },
                "source_links_to_register": [
                    {
                        "source": "api_football",
                        "external_id": "501",
                    }
                ],
                "source_links_to_update": [],
                "candidate_updates": {},
                "source_conflicts": [],
            }
        ],
    }


def setup_client(tmp_path, monkeypatch, plan=None):
    db = tmp_path / "multisource-api.sqlite3"
    app = create_app(db)

    selected = plan or fake_plan()
    calls = {"preview": [], "apply": []}

    def fake_preview(db_path, **kwargs):
        calls["preview"].append(kwargs)
        return deepcopy(selected)

    def fake_apply(db_path, supplied_plan, **kwargs):
        calls["apply"].append(kwargs)
        return {
            "status": "applied",
            "persisted": True,
            "operations": {"matches_inserted": 1},
            "backup_path": str(tmp_path / "backup.sqlite3"),
        }

    monkeypatch.setattr(
        matchiq_sync,
        "prepare_upcoming_sync_preview",
        fake_preview,
    )
    monkeypatch.setattr(
        matchiq_sync,
        "apply_sync_plan",
        fake_apply,
    )

    return TestClient(app), app, calls


def test_preview_uses_safe_default_sources(tmp_path, monkeypatch):
    client, app, calls = setup_client(tmp_path, monkeypatch)

    response = client.post(
        "/api/sources/multisource/preview",
        json={},
    )

    assert response.status_code == 200
    data = response.json()

    assert data["status"] == "ok"
    assert data["can_apply"] is True
    assert data["persisted"] is False
    assert len(data["plan_id"]) >= 32
    assert data["expires_in_seconds"] == 600
    assert len(data["groups"]) == 1

    assert calls["preview"][0]["days_ahead"] == 7
    assert calls["preview"][0]["selected_sources"] == {
        "espn",
        "openfootball",
        "football_data_org",
    }
    assert calls["preview"][0]["openligadb_shortcuts"] is None


def test_preview_rejects_unknown_source_without_collection(
    tmp_path,
    monkeypatch,
):
    client, app, calls = setup_client(tmp_path, monkeypatch)

    response = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["provider_inconnu"]},
    )

    assert response.status_code == 422
    assert calls["preview"] == []


def test_openligadb_requires_explicit_competitions(
    tmp_path,
    monkeypatch,
):
    client, app, calls = setup_client(tmp_path, monkeypatch)

    response = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["openligadb"]},
    )

    assert response.status_code == 422
    assert calls["preview"] == []


def test_successful_apply_consumes_plan_once(tmp_path, monkeypatch):
    client, app, calls = setup_client(tmp_path, monkeypatch)

    preview = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["espn"]},
    )
    assert preview.status_code == 200

    plan_id = preview.json()["plan_id"]

    applied = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )

    assert applied.status_code == 200
    assert applied.json()["status"] == "applied"
    assert applied.json()["persisted"] is True
    assert len(calls["apply"]) == 1

    second_attempt = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )

    assert second_attempt.status_code == 404
    assert len(calls["apply"]) == 1


def test_partial_collection_requires_explicit_approval(
    tmp_path,
    monkeypatch,
):
    client, app, calls = setup_client(
        tmp_path,
        monkeypatch,
        plan=fake_plan(status="partial"),
    )

    preview = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["espn"]},
    )
    assert preview.status_code == 200

    plan_id = preview.json()["plan_id"]

    refused = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )

    assert refused.status_code == 409
    assert len(calls["apply"]) == 0

    approved = client.post(
        "/api/sources/multisource/apply",
        json={
            "plan_id": plan_id,
            "allow_partial": True,
        },
    )

    assert approved.status_code == 200
    assert len(calls["apply"]) == 1
    assert calls["apply"][0]["allow_partial"] is True


def test_expired_plan_is_rejected(tmp_path, monkeypatch):
    client, app, calls = setup_client(tmp_path, monkeypatch)

    preview = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["espn"]},
    )
    assert preview.status_code == 200

    plan_id = preview.json()["plan_id"]

    app.state.multisource_pending_plans[plan_id]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    )

    response = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )

    assert response.status_code == 404
    assert len(calls["apply"]) == 0


def test_stale_plan_is_rejected_and_consumed(tmp_path, monkeypatch):
    client, app, calls = setup_client(tmp_path, monkeypatch)

    def stale_apply(*args, **kwargs):
        calls["apply"].append(kwargs)
        raise matchiq_persistence.StaleReconciliationPlanError(
            "La base a changé depuis l'aperçu."
        )

    monkeypatch.setattr(matchiq_sync, "apply_sync_plan", stale_apply)

    preview = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["espn"]},
    )
    assert preview.status_code == 200

    plan_id = preview.json()["plan_id"]

    response = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )

    assert response.status_code == 409

    retry = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )
    assert retry.status_code == 404


def test_blocked_plan_cannot_be_applied(tmp_path, monkeypatch):
    client, app, calls = setup_client(
        tmp_path,
        monkeypatch,
        plan=fake_plan(
            ambiguous=[{"reason": "Match ambigu"}],
        ),
    )

    preview = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["espn"]},
    )

    assert preview.status_code == 200
    assert preview.json()["can_apply"] is False

    response = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": preview.json()["plan_id"]},
    )

    assert response.status_code == 409
    assert len(calls["apply"]) == 0


def test_public_mode_protects_both_routes(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("MATCHIQ_PUBLIC_MODE", "1")
    monkeypatch.setenv("MATCHIQ_ADMIN_TOKEN", "test-token-matchiq")

    client, app, calls = setup_client(tmp_path, monkeypatch)

    preview = client.post(
        "/api/sources/multisource/preview",
        json={},
    )
    assert preview.status_code == 403

    apply = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": "a" * 43},
    )
    assert apply.status_code == 403

    assert calls["preview"] == []
    assert calls["apply"] == []

    authorized = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["espn"]},
        headers={"x-matchiq-admin": "test-token-matchiq"},
    )
    assert authorized.status_code == 200


def setup_real_persistence_client(tmp_path, monkeypatch, status="ok"):
    """Vraies routes et vraie persistance, mais collecte simulée."""
    import sqlite3

    from backend.app.main import initialize_db
    from backend.app import matchiq_orchestrator
    from scripts.migrate_matchiq_provenance import create_schema

    db = tmp_path / f"real-http-{status}.sqlite3"

    # Base classique + schéma de provenance officiel.
    initialize_db(db)
    conn = sqlite3.connect(db)
    try:
        create_schema(conn)
        conn.commit()
    finally:
        conn.close()

    # Les sauvegardes doivent rester dans le répertoire temporaire.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    item = {
        "id": "api-football:501",
        "competition": "France · Ligue 1",
        "home_team": "Paris SG",
        "away_team": "Marseille",
        "kickoff": "2026-11-05T20:00:00+00:00",
        "home_score": None,
        "away_score": None,
        "data_source": "api_football",
        "updated_at": "2026-11-01T08:00:00+00:00",
    }

    collection = {
        "status": status,
        "window_start": "2026-11-01",
        "window_end": "2026-11-07",
        "sources_requested": 1,
        "sources_with_data": 1,
        "sources_failed": 0,
        "sources_skipped": 0,
        "records_collected": 1,
        "items": [item],
        "sources": {
            "api_football": {
                "source": "api_football",
                "source_label": "API-Football",
                "status": "partial" if status == "partial" else "success",
                "records_found": 1,
                "items": [item],
                "failures": (
                    ["Échec simulé sur une autre compétition."]
                    if status == "partial" else []
                ),
                "note": None,
                "metrics": {},
            }
        },
        "persisted": False,
    }

    calls = []

    def fake_collect(**kwargs):
        calls.append(kwargs)
        return deepcopy(collection)

    monkeypatch.setattr(
        matchiq_orchestrator,
        "collect_upcoming",
        fake_collect,
    )

    return TestClient(create_app(db)), db, calls


def test_http_end_to_end_real_persistence_and_backup(
    tmp_path,
    monkeypatch,
):
    client, db, calls = setup_real_persistence_client(
        tmp_path,
        monkeypatch,
    )

    preview = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["api_football"]},
    )

    assert preview.status_code == 200
    preview_data = preview.json()

    assert preview_data["status"] == "ok"
    assert preview_data["can_apply"] is True
    assert preview_data["persisted"] is False
    assert len(calls) == 1
    assert calls[0]["selected_sources"] == {"api_football"}

    # La véritable base ne doit pas avoir été modifiée par l'aperçu.
    import sqlite3
    conn = sqlite3.connect(db)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM matches"
        ).fetchone()[0] == 0
    finally:
        conn.close()

    applied = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": preview_data["plan_id"]},
    )

    assert applied.status_code == 200, applied.text
    result = applied.json()

    assert result["status"] == "applied"
    assert result["persisted"] is True

    conn = sqlite3.connect(db)
    try:
        matches = conn.execute(
            """
            SELECT competition, home_team, away_team
            FROM matches
            """
        ).fetchall()

        links = conn.execute(
            """
            SELECT source, external_id
            FROM matchiq_match_sources
            WHERE entity_type = 'fixture'
            """
        ).fetchall()

        observations = conn.execute(
            """
            SELECT COUNT(*)
            FROM matchiq_match_observations
            WHERE entity_type = 'fixture'
            """
        ).fetchone()[0]

        integrity = conn.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]
    finally:
        conn.close()

    assert matches == [
        ("France · Ligue 1", "Paris SG", "Marseille")
    ]
    assert links == [("api_football", "501")]
    assert observations > 0
    assert integrity == "ok"

    backups = list(
        (tmp_path / "home" / ".matchiq-backups").glob(
            "matchiq_pre_reconciliation_*.sqlite3"
        )
    )

    assert len(backups) == 1

    # La sauvegarde doit représenter l'état antérieur à l'écriture.
    backup_conn = sqlite3.connect(backups[0])
    try:
        assert backup_conn.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0] == "ok"

        assert backup_conn.execute(
            "SELECT COUNT(*) FROM matches"
        ).fetchone()[0] == 0
    finally:
        backup_conn.close()


def test_http_partial_collection_requires_real_approval(
    tmp_path,
    monkeypatch,
):
    client, db, calls = setup_real_persistence_client(
        tmp_path,
        monkeypatch,
        status="partial",
    )

    preview = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["api_football"]},
    )

    assert preview.status_code == 200
    data = preview.json()

    assert data["status"] == "partial"
    assert data["can_apply"] is True
    plan_id = data["plan_id"]

    # Le refus ne doit pas consommer le plan.
    refused = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )

    assert refused.status_code == 409

    # L'approbation explicite permet l'application réelle.
    approved = client.post(
        "/api/sources/multisource/apply",
        json={
            "plan_id": plan_id,
            "allow_partial": True,
        },
    )

    assert approved.status_code == 200
    assert approved.json()["persisted"] is True

    import sqlite3
    conn = sqlite3.connect(db)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM matches"
        ).fetchone()[0] == 1
    finally:
        conn.close()

    assert len(calls) == 1


def test_http_real_persistence_rejects_database_changed_after_preview(
    tmp_path,
    monkeypatch,
):
    client, db, calls = setup_real_persistence_client(
        tmp_path,
        monkeypatch,
    )

    preview = client.post(
        "/api/sources/multisource/preview",
        json={"selected_sources": ["api_football"]},
    )

    assert preview.status_code == 200
    plan_id = preview.json()["plan_id"]

    # Simule une modification concurrente de la base.
    import sqlite3
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            """
            INSERT INTO matches (
                id, competition, home_team, away_team, kickoff,
                home_score, away_score, data_source, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "concurrent:1",
                "Test",
                "Equipe A",
                "Equipe B",
                "2026-11-06T18:00:00+00:00",
                None,
                None,
                "test",
                "2026-11-01T09:00:00+00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    applied = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )

    assert applied.status_code == 409
    assert "base a changé" in applied.json()["detail"].lower()

    # Le plan périmé a été consommé et aucune source n'a été liée.
    retry = client.post(
        "/api/sources/multisource/apply",
        json={"plan_id": plan_id},
    )
    assert retry.status_code == 404

    conn = sqlite3.connect(db)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM matches"
        ).fetchone()[0] == 1

        assert conn.execute(
            "SELECT COUNT(*) FROM matchiq_match_sources"
        ).fetchone()[0] == 0
    finally:
        conn.close()

    assert len(calls) == 1
