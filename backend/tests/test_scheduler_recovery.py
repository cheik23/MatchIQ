"""Reprise après interruption, verrous et budget partagé du scheduler.

Tous les tests utilisent un répertoire temporaire : aucun appel réseau, aucune
écriture dans la base réelle, aucun quota consommé.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import matchiq_v3_automation as automation


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    usage = tmp_path / "usage"
    locks = tmp_path / "locks"
    state = tmp_path / "state"
    reports = tmp_path / "reports"
    db = tmp_path / "matchiq.sqlite3"
    for path in (usage, locks, state):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(automation, "API_USAGE_DIR", usage)
    monkeypatch.setattr(automation, "LOCK_DIR", locks)
    monkeypatch.setattr(automation, "STATE_DIR", state)
    monkeypatch.setattr(automation, "REPORT_DIR", reports)
    monkeypatch.setattr(automation, "DB", db)
    return {"usage": usage, "locks": locks, "state": state, "db": db,
            "reports": reports, "tmp": tmp_path}


def _usage_file(sandbox) -> Path:
    day = datetime.now(timezone.utc).date().isoformat()
    return sandbox["usage"] / f"usage_{day}.json"


def test_budget_reservation_is_atomic_and_never_exceeds_cap(sandbox):
    first = automation.reserve_api_budget("odds", 8)
    second = automation.reserve_api_budget("availability", 6)
    assert first["granted"] == 8
    assert second["granted"] == 6
    # 14 réservés sur 20 : une troisième tâche ne peut prendre que 6.
    third = automation.reserve_api_budget("standings-extra", 10)
    assert third["granted"] == 6
    assert automation._api_football_budget()["usable"] == 0
    payload = json.loads(_usage_file(sandbox).read_text(encoding="utf-8"))
    assert payload["reserved"] == {"odds": 8, "availability": 6, "standings-extra": 6}


def test_release_returns_unused_budget_without_erasing_real_calls(sandbox):
    automation.reserve_api_budget("odds", 8)
    path = _usage_file(sandbox)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["requests"] = 3  # trois appels réellement effectués
    path.write_text(json.dumps(payload), encoding="utf-8")
    result = automation.release_api_budget("odds")
    assert result["released"] == 8
    budget = automation._api_football_budget()
    assert budget["usable"] == automation.API_LOCAL_DAILY_CAP - 3
    assert budget["requests_used"] == 3


def test_two_tasks_cannot_both_take_the_last_budget(sandbox):
    automation.reserve_api_budget("odds", 18)
    remaining = automation.reserve_api_budget("availability", 6)
    assert remaining["granted"] == 2
    assert automation.reserve_api_budget("links", 5)["granted"] == 0


def test_dead_lock_is_reclaimed_immediately_but_live_lock_is_respected(sandbox):
    lock = sandbox["locks"] / "odds.lock"
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    lock.write_text(json.dumps({"pid": dead.pid, "started_at": "2026-11-30T00:00:00+00:00"}))
    acquired, path = automation._lock("odds")
    assert acquired is not None and path == lock
    acquired.unlink(missing_ok=True)

    lock.write_text(json.dumps({"pid": os.getpid(), "started_at": "2026-11-30T00:00:00+00:00"}))
    blocked, _ = automation._lock("odds")
    assert blocked is None


def test_expired_lock_is_reclaimed(sandbox):
    lock = sandbox["locks"] / "availability.lock"
    lock.write_text(json.dumps({"pid": os.getpid()}))
    old = (datetime.now(timezone.utc) - timedelta(hours=7)).timestamp()
    os.utime(lock, (old, old))
    acquired, _ = automation._lock("availability")
    assert acquired is not None


def test_checkpoint_survives_restart_and_is_atomic(sandbox):
    automation.save_checkpoint("availability", {"m1": "2026-11-30T01:00:00+00:00"})
    restored = automation.load_checkpoint("availability")
    assert restored["completed"] == {"m1": "2026-11-30T01:00:00+00:00"}
    automation.save_checkpoint(
        "availability", {**restored["completed"], "m2": "2026-11-30T01:05:00+00:00"}
    )
    assert set(automation.load_checkpoint("availability")["completed"]) == {"m1", "m2"}
    # Aucun fichier temporaire ne doit subsister après écriture.
    assert not list(sandbox["state"].glob("*.tmp"))


def _prepare_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE matches (
            id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT,
            kickoff TEXT, home_score INTEGER, away_score INTEGER,
            data_source TEXT, updated_at TEXT
        );
        CREATE TABLE matchiq_odds_cache (
            fixture_id TEXT PRIMARY KEY, match_id TEXT NOT NULL, odds_json TEXT NOT NULL,
            captured_at TEXT NOT NULL, raw_events INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'ok'
        );
        CREATE TABLE lineups (
            fixture_id TEXT, team_id TEXT, player_key TEXT, is_starter INTEGER,
            status TEXT, observed_at TEXT
        );
        CREATE TABLE availability_events (
            event_id TEXT PRIMARY KEY, player_key TEXT, team_id TEXT, event_type TEXT,
            status TEXT, expected_return TEXT, start_date TEXT, end_date TEXT,
            source TEXT, reliability REAL, observed_at TEXT
        );
        """
    )
    soon = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()
    conn.execute(
        "INSERT INTO matches VALUES ('m1','Ligue 1','A','B',?,NULL,NULL,'test',?)",
        (soon, soon),
    )
    conn.execute(
        "INSERT INTO matchiq_odds_cache VALUES ('fx1','m1','{}',?,'0','ok')", (soon,)
    )
    conn.commit()
    conn.close()


def test_availability_resumes_from_checkpoint_without_double_fetch(sandbox, monkeypatch):
    _prepare_db(sandbox["db"])
    automation.save_checkpoint("availability", {"m1": "2026-11-30T01:00:00+00:00"})
    calls: list[str] = []

    def fake_lineups(fixture_id):
        calls.append(fixture_id)
        return [], {"daily_quota_remaining": 10}

    def fake_injuries(fixture_id):
        calls.append(fixture_id)
        return [], {"daily_quota_remaining": 9}

    monkeypatch.setattr(automation, "fetch_fixture_lineups", fake_lineups)
    monkeypatch.setattr(automation, "fetch_fixture_injuries", fake_injuries)
    report = automation._availability(apply=True)
    assert calls == []
    assert report["matches"][0]["status"] == "already_done"
    assert report["requests_spent"] == 0


def test_availability_interrupted_after_one_match_does_not_refetch_it(sandbox, monkeypatch):
    _prepare_db(sandbox["db"])
    store_calls: list[str] = []
    monkeypatch.setattr(automation, "fetch_fixture_lineups", lambda f: ([], {"daily_quota_remaining": 9}))
    monkeypatch.setattr(automation, "fetch_fixture_injuries", lambda f: ([], {"daily_quota_remaining": 8}))
    monkeypatch.setattr(automation, "store_fixture_lineups", lambda *a, **k: {})
    monkeypatch.setattr(
        automation, "store_availability_events",
        lambda conn, match, injuries: store_calls.append(str(match["id"])) or {},
    )
    first = automation._availability(apply=True)
    assert first["requests_spent"] == 2
    assert store_calls == ["m1"]
    second = automation._availability(apply=True)
    assert second["requests_spent"] == 0
    assert second["matches"][0]["status"] == "already_done"
    assert store_calls == ["m1"]


def test_budget_refusal_happens_before_any_network_call(sandbox, monkeypatch):
    _prepare_db(sandbox["db"])
    automation.reserve_api_budget("odds", 20)  # budget entièrement réservé ailleurs
    called = {"fetch": 0}

    def forbidden(*args, **kwargs):
        called["fetch"] += 1
        raise AssertionError("aucun appel réseau ne doit être tenté")

    monkeypatch.setattr(automation, "fetch_fixture_lineups", forbidden)
    monkeypatch.setattr(automation, "fetch_fixture_injuries", forbidden)
    report = automation._availability(apply=True)
    assert called["fetch"] == 0
    assert report["status"] == "skipped"
    assert "budget" in report["reason"]


def test_lock_is_released_even_when_task_raises(sandbox, monkeypatch):
    monkeypatch.setattr(automation, "_results", lambda apply: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(sys, "argv", ["scheduler", "--task", "results", "--apply"])
    code = automation.main()
    assert code == 1
    assert not (sandbox["locks"] / "results.lock").exists()
    reports = list(sandbox["reports"].glob("automation-results-*.json"))
    assert len(reports) == 1
    payload = json.loads(reports[0].read_text(encoding="utf-8"))
    assert payload["status"] == "error"
    assert "boom" in payload["error"]
