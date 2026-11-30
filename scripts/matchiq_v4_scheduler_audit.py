"""Audit des tâches planifiées : cron réel, derniers rapports, quotas, idempotence.

Lecture seule (crontab -l, rapports JSON, verrous). Aucune tâche n'est lancée.

    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v4_scheduler_audit
"""
from __future__ import annotations

import argparse
import glob
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

TASKS = ("fixtures", "results", "standings", "odds", "availability", "links")
EXPECTED = {
    "fixtures": "30 5 * * *",
    "results": "0 6 * * *",
    "standings": "0 7 * * *",
    "odds": "15 */6 * * *",
    "availability": "45 */3 * * *",
    "links": "30 4 * * 1",
}


def _crontab() -> dict:
    if shutil.which("crontab") is None:
        return {"available": False, "reason": "crontab absent de l'environnement"}
    completed = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=15)
    if completed.returncode != 0:
        return {"available": False, "reason": completed.stderr.strip()[:200]}
    lines = [line for line in completed.stdout.splitlines() if "matchiq_v3_automation" in line]
    installed = {}
    for task in TASKS:
        match = next((line for line in lines if f"--task {task}" in line), None)
        installed[task] = {
            "present": match is not None,
            "line": match,
            "expected": EXPECTED[task],
            "matches_expected": bool(match and match.startswith(EXPECTED[task])),
        }
    return {"available": True, "entries": installed, "raw_count": len(lines)}


def _reports(directory: str) -> dict:
    per_task = {}
    for task in TASKS:
        paths = sorted(glob.glob(f"{directory}/automation-{task}-*.json"))
        history = []
        for path in paths[-10:]:
            try:
                payload = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            history.append({
                "report": Path(path).name,
                "status": payload.get("status"),
                "apply": payload.get("apply"),
                "started_at": payload.get("started_at"),
                "finished_at": payload.get("finished_at"),
                "error": payload.get("error"),
                "returncode": payload.get("returncode"),
            })
        successes = [item for item in history if item["status"] in {"applied", "planned", "dry_run"}]
        failures = [item for item in history if item["status"] in {"error", "stale", "fetch_error"}]
        per_task[task] = {
            "runs_seen": len(history),
            "last": history[-1] if history else None,
            "last_success": successes[-1] if successes else None,
            "last_failure": failures[-1] if failures else None,
            "statuses": sorted({str(item["status"]) for item in history}),
        }
    return per_task


def _budget() -> dict:
    """Budget API-Football du jour, lu dans le compteur persistant local."""
    from scripts.matchiq_v3_automation import _api_football_budget, TASK_BUDGET

    state = _api_football_budget()
    return {
        **state,
        "per_task": TASK_BUDGET,
        "guard": (
            "Chaque tâche compare son budget au quota restant avant tout appel ; "
            "si le budget est insuffisant, elle s'arrête en `skipped` sans requête réseau."
        ),
    }


def build(now: datetime, reports_dir: str, lock_dir: str) -> dict:
    locks = sorted(Path(lock_dir).glob("*.lock")) if Path(lock_dir).is_dir() else []
    return {
        "generated_at": now.isoformat(),
        "crontab": _crontab(),
        "tasks": _reports(reports_dir),
        "api_football_budget": _budget(),
        "locks_present": [lock.name for lock in locks],
        "idempotence": {
            "mechanism": (
                "Verrou par tâche (.matchiq-locks/<tâche>.lock, O_EXCL) + rapports horodatés. "
                "Les écritures métier reposent sur des clés primaires et des INSERT OR IGNORE ; "
                "les scripts de réconciliation sont rejouables (dry-run par défaut)."
            ),
            "verified": [
                "rejeu de classify_unscored sans doublon (campagne du 29/11)",
                "escalade des conflits idempotente (4 lignes au premier passage, 0 ensuite)",
                "quarantaine des scores futurs idempotente (11 puis 0)",
            ],
            "not_verified": [
                "reprise après interruption au milieu d'une tâche réseau",
                "accès concurrent de deux tâches sur la même table SQLite (WAL non testé ici)",
            ],
            "measured_regression_fixed": (
                "Le 29/11 à 23:15 UTC, la tâche odds a consommé les 20 requêtes locales "
                "API-Football du jour puis availability a échoué faute de quota. "
                "Un budget par tâche (odds 8, availability 6) et un contrôle avant "
                "chaque appel empêchent désormais ce scénario ; vérifié par deux "
                "exécutions `--apply` qui se sont arrêtées en `skipped` sans appel réseau."
            ),
        },
        "infrastructure": {
            "host": "WSL local (PC de l'utilisateur)",
            "availability": "uniquement lorsque WSL et le PC sont allumés",
            "note": (
                "Le cron local n'est pas un service 24/7. Aucune infrastructure hébergée "
                "n'a été créée : l'hébergement reste une décision de l'utilisateur."
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reports", default="reports/matchiq_v3_recovery")
    parser.add_argument("--locks", default=".matchiq-locks")
    parser.add_argument("--output", default="reports/matchiq_v4/scheduler_audit.json")
    args = parser.parse_args()
    report = build(datetime.now(timezone.utc), args.reports, args.locks)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "output": args.output,
        "crontab": report["crontab"],
        "tasks": {
            task: {
                "last_status": (item["last"] or {}).get("status"),
                "last_at": (item["last"] or {}).get("started_at"),
                "runs_seen": item["runs_seen"],
                "last_error": (item["last_failure"] or {}).get("error"),
            }
            for task, item in report["tasks"].items()
        },
        "locks_present": report["locks_present"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
