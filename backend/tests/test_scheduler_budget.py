"""Budget API-Football partagé entre tâches planifiées (aucun appel réseau)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from scripts import matchiq_v3_automation as automation


def _usage_file(tmp_path, *, used: int, remote: int | None):
    day = datetime.now(timezone.utc).date().isoformat()
    path = tmp_path / f"usage_{day}.json"
    path.write_text(json.dumps({
        "date": day, "requests": used, "last_request_at": 0, "daily_remaining": remote,
    }), encoding="utf-8")
    return tmp_path


def test_budget_without_usage_file_is_full(tmp_path, monkeypatch):
    monkeypatch.setattr(automation, "API_USAGE_DIR", tmp_path)
    budget = automation._api_football_budget()
    assert budget["requests_used"] == 0
    assert budget["usable"] == automation.API_LOCAL_DAILY_CAP


def test_budget_counts_local_requests(tmp_path, monkeypatch):
    monkeypatch.setattr(automation, "API_USAGE_DIR", _usage_file(tmp_path, used=18, remote=None))
    budget = automation._api_football_budget()
    assert budget["requests_used"] == 18
    assert budget["usable"] == 2


def test_budget_keeps_provider_reserve(tmp_path, monkeypatch):
    monkeypatch.setattr(automation, "API_USAGE_DIR", _usage_file(tmp_path, used=0, remote=8))
    budget = automation._api_football_budget()
    assert budget["usable"] == 8 - automation.API_DAILY_RESERVE


def test_budget_never_negative(tmp_path, monkeypatch):
    monkeypatch.setattr(automation, "API_USAGE_DIR", _usage_file(tmp_path, used=25, remote=0))
    budget = automation._api_football_budget()
    assert budget["usable"] == 0


def test_task_budgets_leave_room_for_availability():
    # La tâche odds ne doit pas absorber tout le plafond local.
    assert automation.TASK_BUDGET["odds"] + automation.TASK_BUDGET["availability"] <= automation.API_LOCAL_DAILY_CAP
    assert automation.TASK_BUDGET["availability"] >= 2
