from __future__ import annotations

import os
import json
import sys
import time

import scripts.matchiq_v3_automation as automation
from scripts.matchiq_v3_automation import LOCK_DIR, _lock


def test_automation_lock_is_exclusive_and_stale_lock_is_recovered():
    task = "audit-lock-test"
    stale = LOCK_DIR / f"{task}.lock"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.unlink(missing_ok=True)
    acquired, path = _lock(task)
    assert acquired is not None and path == stale
    second, _ = _lock(task)
    assert second is None
    os.utime(stale, (time.time() - 7 * 3600, time.time() - 7 * 3600))
    recovered, recovered_path = _lock(task)
    assert recovered is not None
    recovered.unlink(missing_ok=True)


def test_automation_error_is_reported_and_lock_is_released(tmp_path, monkeypatch):
    monkeypatch.setattr(automation, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(automation, "REPORT_DIR", tmp_path / "reports")

    def boom():
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(automation, "_links", boom)
    monkeypatch.setattr(sys, "argv", ["matchiq_v3_automation", "--task", "links"])
    assert automation.main() == 1
    reports = list((tmp_path / "reports").glob("automation-links-*.json"))
    assert len(reports) == 1
    payload = json.loads(reports[0].read_text(encoding="utf-8"))
    assert payload["status"] == "error"
    assert "simulated failure" in payload["error"]
    assert not (tmp_path / "locks" / "links.lock").exists()
