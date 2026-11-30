from __future__ import annotations

import json

from backend.app.collection_engine import Observation, StagingStore


def test_staging_store_preserves_raw_payload_and_provenance(tmp_path):
    store = StagingStore(tmp_path / "staging.sqlite3")
    run_id = store.start_run(
        source="unit-test",
        source_url="https://example.test",
        license_id="TEST-LICENSE",
        attribution="Example attribution",
    )
    payload = {"match": {"score": [2, 1]}, "events": [{"type": "Shot"}]}
    counts = store.save_observations(
        run_id,
        source="unit-test",
        license_id="TEST-LICENSE",
        attribution="Example attribution",
        observations=[
            Observation(
                dataset="matches",
                external_id="match-1",
                source_url="https://example.test/match/1",
                payload=payload,
                retrieved_at="2026-11-30T10:00:00+00:00",
            )
        ],
    )
    store.finish_run(run_id)

    assert counts.seen == 1
    assert counts.inserted == 1
    assert counts.duplicates == 0
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM raw_observations").fetchone()
    assert json.loads(row["payload_json"]) == payload
    assert row["source"] == "unit-test"
    assert row["license_id"] == "TEST-LICENSE"
    assert row["attribution"] == "Example attribution"
    assert row["first_run_id"] == run_id
    assert store.run_summary(run_id)["status"] == "completed"


def test_identical_payload_is_deduplicated_but_new_version_is_kept(tmp_path):
    store = StagingStore(tmp_path / "staging.sqlite3")
    first = store.start_run(
        source="unit-test", source_url="https://example.test",
        license_id="TEST", attribution="Attribution",
    )
    observation = Observation("fixtures", "fixture-9", "https://example.test/9", {"score": [1, 0]})
    first_counts = store.save_observations(
        first, source="unit-test", license_id="TEST", attribution="Attribution",
        observations=[observation],
    )
    store.finish_run(first)

    second = store.start_run(
        source="unit-test", source_url="https://example.test",
        license_id="TEST", attribution="Attribution",
    )
    same = store.save_observations(
        second, source="unit-test", license_id="TEST", attribution="Attribution",
        observations=[observation],
    )
    changed = store.save_observations(
        second, source="unit-test", license_id="TEST", attribution="Attribution",
        observations=[
            Observation("fixtures", "fixture-9", "https://example.test/9", {"score": [2, 0]})
        ],
    )
    store.finish_run(second)

    assert first_counts.inserted == 1
    assert same.duplicates == 1
    assert changed.inserted == 1
    with store._connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM raw_observations WHERE source='unit-test' AND external_id='fixture-9'"
        ).fetchone()[0]
        last_run = conn.execute(
            "SELECT last_seen_run_id FROM raw_observations WHERE payload_json LIKE '%1,0%'"
        ).fetchone()[0]
    assert count == 2
    assert last_run == second


def test_checkpoints_are_scoped_by_source_dataset_and_competition(tmp_path):
    store = StagingStore(tmp_path / "staging.sqlite3")
    assert store.get_checkpoint(source="openligadb", dataset="matchday", scope_key="bl1:2026:1") is None
    store.set_checkpoint(
        source="openligadb", dataset="matchday", scope_key="bl1:2026:1",
        value="2026-11-30T09:00:00Z",
    )
    assert store.get_checkpoint(source="openligadb", dataset="matchday", scope_key="bl1:2026:1") == "2026-11-30T09:00:00Z"
    assert store.get_checkpoint(source="openligadb", dataset="matchday", scope_key="bl1:2026:2") is None


def test_invalid_json_payload_is_rejected_without_partial_insert(tmp_path):
    store = StagingStore(tmp_path / "staging.sqlite3")
    run_id = store.start_run(
        source="unit-test", source_url="https://example.test",
        license_id="TEST", attribution="Attribution",
    )
    try:
        try:
            store.save_observations(
                run_id, source="unit-test", license_id="TEST", attribution="Attribution",
                observations=[
                    Observation("dataset", "id", "https://example.test/id", {"bad": object()})
                ],
            )
            assert False, "ValueError attendu"
        except ValueError:
            pass
    finally:
        store.finish_run(run_id, status="failed", error="invalid test payload")
    assert store.counts()["observations"] == 0



def test_staging_store_refuses_primary_matchiq_database_path(tmp_path, monkeypatch):
    primary = tmp_path / "main.sqlite3"
    monkeypatch.setenv("MATCHIQ_DB_PATH", str(primary))
    try:
        StagingStore(primary)
        assert False, "La base principale ne doit pas être acceptée comme staging."
    except ValueError as exc:
        assert "base principale MatchIQ" in str(exc)
    assert not primary.exists()
