"""Orchestrateur d'actualisation MatchIQ 3.1.

Exemples :
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task links
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task results --apply
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task standings --apply
    PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task odds --apply

Aucun appel réseau n'est effectué sans --apply. Les tâches sont verrouillées
individuellement ; une erreur n'empêche pas les autres tâches indépendantes.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.v3.identity import resolve_fixture_identities  # noqa: E402
from backend.app.api_football_provider import fetch_fixture_injuries, fetch_fixture_lineups  # noqa: E402
from backend.app.v3.recovery import (  # noqa: E402
    apply_result_plan,
    backfill_fixture_source_links,
    build_result_plan,
    classify_unscored,
    ensure_recovery_tables,
    fixture_identity,
    link_player_statistics,
    seed_resolution,
    store_availability_events,
    store_fixture_lineups,
)

SNAPSHOT = ROOT / "reports" / "matchiq_v3_recovery" / "results_snapshot.json"
REPORT_DIR = ROOT / "reports" / "matchiq_v3_recovery"
LOCK_DIR = ROOT / ".matchiq-locks"
DB = ROOT / "backend" / "matchiq.sqlite3"

# Budget API-Football partagé entre tâches : le plafond local du fournisseur
# (20 requêtes/jour, réserve de 5) est global. Sans répartition explicite, la
# tâche `odds` consommait tout le budget et `availability` échouait ensuite.
API_USAGE_DIR = Path.home() / ".cache" / "matchiq" / "api_football"
API_LOCAL_DAILY_CAP = 20
API_DAILY_RESERVE = 5
TASK_BUDGET = {"odds": 8, "availability": 6}
STATE_DIR = ROOT / ".matchiq-state"
PROSPECTIVE_MAX_MATCHES = int(os.environ.get("MATCHIQ_PROSPECTIVE_MAX", "10"))

TASKS = {
    "results": {
        "frequency": "quotidien (06:00 UTC)", "sources": ["football-data.org", "ESPN"],
        "quota": "football-data.org 10 req/min ; ESPN public",
        "network": True, "stale_after_hours": 24,
        "note": "Le réseau n'est appelé que si l'instantané est périmé (> 24 h).",
    },
    "fixtures": {
        "frequency": "quotidien (05:30 UTC)", "sources": ["ESPN", "football-data.org", "OpenFootball"],
        "quota": "ESPN public ; football-data.org 10 req/min", "network": True,
    },
    "standings": {
        "frequency": "quotidien (07:00 UTC)", "sources": ["football-data.org"],
        "quota": "5 requêtes pour PL/SA/PD/BL1/FL1", "network": True,
    },
    "odds": {
        "frequency": "toutes les 6 h dans la fenêtre J-14 → J-1",
        "sources": ["API-Football"], "quota": "100/j, 10/min, plafond local 5/match",
        "network": True, "task_budget": TASK_BUDGET["odds"],
        "note": "Budget partagé : la tâche s'arrête avant d'épuiser le quota disponible.",
    },
    "links": {
        "frequency": "hebdomadaire", "sources": ["base locale"],
        "quota": "aucun appel réseau", "network": False,
    },
    "prospective": {
        "frequency": "quotidien (05:45 UTC), avant les rencontres du jour",
        "sources": ["base locale"],
        "quota": "aucun appel réseau", "network": False,
        "note": "Enregistre les prédictions pré-match des prochaines rencontres ; "
                "idempotent par (rencontre, marché, version de modèle).",
    },
    "settle": {
        "frequency": "quotidien (06:15, heure locale)",
        "sources": ["base locale (résultats déjà collectés)"],
        "quota": "aucun appel réseau", "network": False,
        "note": "Règle les prédictions des rencontres terminées ; ne modifie jamais la prédiction.",
    },
    "calibrate": {
        "frequency": "quotidien après le règlement (heure locale)",
        "sources": ["journal live des prédictions réglées"],
        "quota": "aucun appel réseau", "network": False,
        "note": "Évalue les calibrations chronologiques live ; réutilise une fenêtre inchangée et refuse les échantillons insuffisants.",
    },
    "availability": {
        "frequency": "toutes les 3 h, rencontres dans les 36 h",
        "sources": ["API-Football"],
        "quota": "2 appels/match, 2 matchs/run maximum", "network": True,
        "task_budget": TASK_BUDGET["availability"],
        "note": "Contrôle de budget avant chaque rencontre ; arrêt propre si épuisé.",
    },
}


def _usage_path(day: str | None = None) -> Path:
    day = day or datetime.now(timezone.utc).date().isoformat()
    return API_USAGE_DIR / f"usage_{day}.json"


def _read_usage(path: Path, day: str) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        payload = {}
    if payload.get("date") != day:
        return {"date": day, "requests": 0, "reserved": {}, "daily_remaining": None}
    payload.setdefault("requests", 0)
    payload.setdefault("reserved", {})
    return payload


@contextmanager
def budget_lock(day: str | None = None):
    """Verrou inter-processus du compteur de quota (une seule vérité)."""
    day = day or datetime.now(timezone.utc).date().isoformat()
    API_USAGE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = API_USAGE_DIR / f"usage_{day}.lock"
    handle = open(lock_path, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        yield lock_path
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _reserved_total(usage: dict, *, exclude_task: str | None = None) -> int:
    total = 0
    for task, count in (usage.get("reserved") or {}).items():
        if task == exclude_task:
            continue
        try:
            total += max(0, int(count))
        except (TypeError, ValueError):
            continue
    return total


def _api_football_budget() -> dict:
    """Lit le compteur local persistant, sans aucun appel réseau."""
    day = datetime.now(timezone.utc).date().isoformat()
    path = _usage_path(day)
    with budget_lock(day):
        usage = _read_usage(path, day)
    used = int(usage.get("requests", 0) or 0)
    reserved = _reserved_total(usage)
    remote = usage.get("daily_remaining")
    remaining_local = max(0, API_LOCAL_DAILY_CAP - used - reserved)
    if remote is not None:
        try:
            remaining_local = min(remaining_local, max(0, int(remote) - API_DAILY_RESERVE))
        except (TypeError, ValueError):
            pass
    return {
        "date": day,
        "requests_used": used,
        "reserved": reserved,
        "local_cap": API_LOCAL_DAILY_CAP,
        "remote_remaining": remote,
        "reserve": API_DAILY_RESERVE,
        "usable": remaining_local,
        "usage_file": str(path),
    }


def reserve_api_budget(task: str, count: int) -> dict:
    """Réserve atomiquement jusqu'à `count` appels pour une tâche.

    Sans réservation, deux tâches lancées en parallèle lisaient le même quota
    restant et pouvaient le dépasser ensemble. La réservation est écrite dans
    le fichier d'usage sous verrou, puis libérée en fin de tâche.
    """
    day = datetime.now(timezone.utc).date().isoformat()
    path = _usage_path(day)
    requested = max(0, int(count))
    with budget_lock(day):
        usage = _read_usage(path, day)
        used = int(usage.get("requests", 0) or 0)
        others = _reserved_total(usage, exclude_task=task)
        available = max(0, API_LOCAL_DAILY_CAP - used - others)
        remote = usage.get("daily_remaining")
        if remote is not None:
            try:
                available = min(available, max(0, int(remote) - API_DAILY_RESERVE))
            except (TypeError, ValueError):
                pass
        granted = min(requested, available)
        usage.setdefault("reserved", {})[task] = granted
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(usage, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"task": task, "requested": requested, "granted": granted,
            "available_before": available, "usage_file": str(path)}


def release_api_budget(task: str) -> dict:
    """Libère la réservation d'une tâche (les appels réels restent comptés)."""
    day = datetime.now(timezone.utc).date().isoformat()
    path = _usage_path(day)
    released = 0
    with budget_lock(day):
        usage = _read_usage(path, day)
        reserved = usage.setdefault("reserved", {})
        try:
            released = int(reserved.pop(task, 0) or 0)
        except (TypeError, ValueError):
            released = 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(usage, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"task": task, "released": released}


def _state_path(task: str) -> Path:
    day = datetime.now(timezone.utc).date().isoformat()
    return STATE_DIR / f"{task}-{day}.json"


def load_checkpoint(task: str) -> dict:
    """Checkpoint journalier : ce qui a déjà été traité avec succès."""
    path = _state_path(task)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"task": task, "completed": {}, "updated_at": None}
    payload.setdefault("completed", {})
    return payload


def save_checkpoint(task: str, completed: dict) -> None:
    path = _state_path(task)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "task": task,
        "completed": completed,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def _lock(task: str):
    """Verrou de tâche ; un verrou d'un processus mort est repris immédiatement."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    path = LOCK_DIR / f"{task}.lock"
    if path.exists():
        age = time.time() - path.stat().st_mtime
        holder = None
        try:
            holder = json.loads(path.read_text(encoding="utf-8")).get("pid")
        except (OSError, ValueError, TypeError):
            holder = None
        stale = age >= 6 * 3600 or holder is None or not _pid_alive(holder)
        if not stale:
            return None, path
        path.unlink(missing_ok=True)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return None, path
    with os.fdopen(descriptor, "w") as handle:
        handle.write(json.dumps({
            "pid": os.getpid(),
            "started_at": datetime.now(timezone.utc).isoformat(),
        }))
    return path, path


def _finalize_status(report: dict) -> dict:
    """Un sous-processus sans statut explicite ne doit jamais paraître opérationnel."""
    if report.get("status") is None:
        report["status"] = "applied" if report.get("returncode") == 0 else "error"
    return report


def _subprocess(module: str, args: list[str]) -> dict:
    completed = subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout[-2000:],
        "stderr": completed.stderr[-1000:],
    }


def _results(apply: bool) -> dict:
    if not SNAPSHOT.is_file():
        return {"status": "skipped", "reason": "instantané absent"}
    payload = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    generated = datetime.fromisoformat(payload["generated_at"])
    age_hours = (datetime.now(timezone.utc) - generated).total_seconds() / 3600
    if age_hours > TASKS["results"]["stale_after_hours"]:
        if not apply:
            return {"status": "stale", "age_hours": round(age_hours, 2)}
        # Le snapshot 3.1 était produit par un CLI séparé. Pour que
        # l'ordonnanceur actualise réellement les résultats, on le régénère
        # avant de construire le plan ; le fetch reste borné par les quotas.
        fetched = _subprocess("scripts.matchiq_v3_recover", ["--fetch"])
        if fetched["returncode"] != 0:
            return {"status": "fetch_error", "age_hours": round(age_hours, 2),
                    "fetch": fetched}
        payload = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        generated = datetime.fromisoformat(payload["generated_at"])
        age_hours = (datetime.now(timezone.utc) - generated).total_seconds() / 3600
        if age_hours > TASKS["results"]["stale_after_hours"]:
            return {"status": "stale_after_fetch", "age_hours": round(age_hours, 2)}
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        ensure_recovery_tables(conn)
        plan = build_result_plan(conn, payload.get("results") or [])
        if not apply:
            return {"status": "planned", "summary": plan["summary"]}
        seeded = seed_resolution(conn)
        applied = apply_result_plan(conn, plan)
        identities = [
            ident for ident in (fixture_identity(row) for row in payload.get("results") or [])
            if ident is not None
        ]
        classified = classify_unscored(conn, result_identities=identities)
        return {"status": "applied", "seeded": seeded, "applied": applied, "classified": classified}
    finally:
        conn.close()


def _fixtures(apply: bool) -> dict:
    if not apply:
        return {"status": "dry_run", "note": "collecte réseau désactivée sans --apply"}
    from backend.app.matchiq_sync import apply_sync_plan, prepare_upcoming_sync_preview

    plan = prepare_upcoming_sync_preview(
        DB, days_ahead=30,
        selected_sources={"espn", "football_data_org", "openfootball"},
    )
    report = {"status": plan.get("sync_metadata", {}).get("status"),
              "groups": len(plan.get("groups") or []),
              "ambiguous": len(plan.get("ambiguous") or [])}
    plan["ambiguous"] = []
    report["applied"] = apply_sync_plan(
        DB, plan, dry_run=False, allow_partial=True, backup_dir=ROOT / ".matchiq-backups",
    )
    return report


def _links() -> dict:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        return {
            "fixture_links": backfill_fixture_source_links(conn),
            "player_links": link_player_statistics(conn),
            "identities": resolve_fixture_identities(conn),
        }
    finally:
        conn.close()


def _prospective(apply: bool) -> dict:
    """Capture les prédictions pré-match des prochaines rencontres (local seul).

    Aucune collecte externe : les résultats historiques déjà en base suffisent.
    L'écriture est idempotente : une prédiction déjà enregistrée pour la même
    rencontre, le même marché et la même version de modèle n'est pas dupliquée.
    """
    if not apply:
        return {"status": "dry_run", "note": "écriture désactivée sans --apply"}
    from backend.app.v2.journal import record_predictions
    from backend.app.recommendation_service import build_historical_timeline
    from backend.app.v3.model_inputs import predict

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        matches = [dict(row) for row in conn.execute(
            "SELECT * FROM matches WHERE kickoff > ? AND home_score IS NULL "
            "ORDER BY kickoff LIMIT ?",
            (now_iso, PROSPECTIVE_MAX_MATCHES),
        )]
        if not matches:
            return {"status": "nothing_to_do", "reason": "aucune rencontre future"}
        history = [dict(row) for row in conn.execute(
            "SELECT * FROM historical_matches WHERE home_score IS NOT NULL "
            "AND away_score IS NOT NULL ORDER BY kickoff DESC"
        )]
        timeline = build_historical_timeline(history)
        from backend.app.recommendation_service import competition_family, history_before

        written = 0
        skipped = 0
        registered = 0
        for match in matches:
            family = competition_family(match.get("competition"))
            rows = history_before(timeline, family, match.get("kickoff"))
            try:
                prediction = predict(conn, match, history_rows=rows, as_of=now_iso)
            except Exception as exc:  # historique insuffisant, match invalide…
                skipped += 1
                continue
            context = prediction.get("unified_context") or {}
            count = record_predictions(
                conn, match, prediction,
                mode=str(context.get("mode") or "unknown"),
                coverage=(context.get("coverage") or {}).get("ratio") if isinstance(context, dict) else None,
            )
            written += count
            registered += 1
        return {"status": "applied", "matches_considered": len(matches),
                "predictions_registered": registered, "rows_written": written,
                "skipped": skipped, "checkpoint": str(_state_path("prospective"))}
    finally:
        conn.close()


def _settle(apply: bool) -> dict:
    """Règle les prédictions terminées avec les résultats locaux (idempotent)."""
    if not apply:
        return {"status": "dry_run"}
    from backend.app.v2.journal import settle_all_finished

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        stats = settle_all_finished(conn)
        return {"status": "applied", **stats}
    finally:
        conn.close()



def _calibrate(apply: bool) -> dict:
    """Évalue les calibrations live après règlement, sans appel réseau."""
    from backend.app.v2.journal import JOURNAL_MARKETS
    from backend.app.v3.learning import calibrate_market, load_samples

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        sample_counts = {
            market: len(load_samples(conn, market, is_backtest=0))
            for market in JOURNAL_MARKETS
        }
        if not apply:
            return {
                "status": "dry_run",
                "source": "live",
                "network": False,
                "minimum_total_per_market": 400,
                "samples": sample_counts,
            }

        results = [
            calibrate_market(conn, market, is_backtest=0)
            for market in JOURNAL_MARKETS
        ]
        written = sum(bool(item.get("written")) for item in results)
        reused = sum(bool(item.get("reused")) for item in results)
        eligible = [item["market"] for item in results if item.get("status") == "validated"]
        rejected = [item["market"] for item in results if item.get("status") == "rejected"]
        insufficient = [
            item["market"] for item in results
            if str(item.get("status", "")).startswith(("insufficient", "degenerate"))
        ]
        return {
            "status": "applied" if written or reused else "insufficient",
            "source": "live",
            "network": False,
            "written": written,
            "reused": reused,
            "validated": eligible,
            "rejected": rejected,
            "insufficient": insufficient,
            "results": results,
        }
    finally:
        conn.close()

def _availability(apply: bool) -> dict:
    if not apply:
        return {"status": "dry_run", "note": "collecte réseau désactivée sans --apply"}
    reservation = reserve_api_budget("availability", int(TASK_BUDGET["availability"]))
    try:
        return _availability_reserved(reservation)
    finally:
        released = release_api_budget("availability")
        reservation["released"] = released.get("released")


def _availability_reserved(reservation: dict) -> dict:
    budget = _api_football_budget()
    allowance = int(reservation.get("granted") or 0)
    if allowance < 2:
        return {
            "status": "skipped",
            "reason": "budget API-Football insuffisant (2 requêtes par rencontre)",
            "budget": budget,
        }
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in conn.execute(
            "SELECT m.*, c.fixture_id FROM matches m JOIN matchiq_odds_cache c ON c.match_id=m.id "
            "WHERE datetime(m.kickoff) >= datetime('now') "
            "AND datetime(m.kickoff) <= datetime('now', '+36 hours') "
            "ORDER BY m.kickoff LIMIT 2",
        )]
        if not rows:
            return {"status": "nothing_to_do",
                    "reason": "aucune rencontre dans les 36 h sans composition ni absence collectée",
                    "budget": budget}
        checkpoint = load_checkpoint("availability")
        completed = dict(checkpoint.get("completed") or {})
        results = []
        spent = 0
        for match in rows:
            if str(match["id"]) in completed:
                results.append({"match_id": match["id"], "status": "already_done"})
                continue
            if spent + 2 > allowance:
                results.append({"match_id": match["id"], "status": "skipped_budget"})
                continue
            fixture_id = str(match["fixture_id"])
            try:
                lineups, lineup_meta = fetch_fixture_lineups(fixture_id)
                injuries, injury_meta = fetch_fixture_injuries(fixture_id)
            except Exception as exc:  # quota, réseau, droits : un match ne bloque pas les autres
                results.append({"match_id": match["id"], "fixture_id": fixture_id,
                                "status": "error", "error": f"{type(exc).__name__}: {exc}"[:300]})
                break
            spent += 2
            results.append({
                "match_id": match["id"], "fixture_id": fixture_id, "status": "ok",
                "lineup_teams": len(lineups), "injuries": len(injuries),
                "lineups_stored": store_fixture_lineups(conn, match["id"], lineups) if lineups else {},
                "availability_stored": store_availability_events(conn, match, injuries),
                "quota": {"lineups": lineup_meta.get("daily_quota_remaining"),
                          "injuries": injury_meta.get("daily_quota_remaining")},
            })
            # Le checkpoint est écrit après le stockage : une interruption ne
            # refait pas un match déjà enregistré, et ne le duplique pas non plus.
            completed[str(match["id"])] = datetime.now(timezone.utc).isoformat()
            save_checkpoint("availability", completed)
        status = "applied" if any(item.get("status") == "ok" for item in results) else "skipped"
        return {"status": status, "matches": results, "budget": budget,
                "requests_spent": spent, "allowance": allowance,
                "checkpoint_size": len(completed)}
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=sorted(TASKS), required=True)
    parser.add_argument("--apply", action="store_true", help="autorise les écritures et appels réseau")
    args = parser.parse_args()

    lock, lock_path = _lock(args.task)
    if lock is None:
        print(json.dumps({"status": "locked", "task": args.task, "lock": str(lock_path)}))
        return 0

    started = datetime.now(timezone.utc)
    report = {"task": args.task, "config": TASKS[args.task], "apply": args.apply,
              "started_at": started.isoformat()}
    try:
        if args.task == "results":
            report.update(_results(args.apply))
        elif args.task == "fixtures":
            report.update(_fixtures(args.apply))
        elif args.task == "links":
            report.update(_links())
            report.setdefault("status", "applied")
        elif args.task == "availability":
            report.update(_availability(args.apply))
        elif args.task == "prospective":
            report.update(_prospective(args.apply))
        elif args.task == "settle":
            report.update(_settle(args.apply))
        elif args.task == "calibrate":
            report.update(_calibrate(args.apply))
        elif args.task == "standings":
            report.update(_subprocess("scripts.matchiq_v3_standings", []) if args.apply
                          else {"status": "dry_run"})
        elif args.task == "odds":
            if not args.apply:
                report.update({"status": "dry_run"})
            else:
                budget = _api_football_budget()
                allowance = min(int(TASK_BUDGET["odds"]), budget["usable"])
                max_matches = min(3, allowance // 5)
                report["budget"] = {**budget, "allowance": allowance,
                                    "max_matches": max_matches}
                if max_matches < 1:
                    report.update({"status": "skipped",
                                   "reason": "budget API-Football insuffisant pour une rencontre (5 requêtes)"})
                else:
                    reservation = reserve_api_budget("odds", max_matches * 5)
                    report["budget"]["reservation"] = reservation
                    try:
                        report.update(_subprocess(
                            "scripts.matchiq_v3_odds",
                            ["--max", str(max_matches), "--skip-covered"],
                        ))
                    finally:
                        report["budget"]["released"] = release_api_budget("odds").get("released")
        _finalize_status(report)
    except Exception as exc:
        report.update({"status": "error", "error": f"{type(exc).__name__}: {exc}"[:500]})
    finally:
        lock.unlink(missing_ok=True)
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f"automation-{args.task}-{started.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({**report, "report": str(path)}, ensure_ascii=False, indent=2))
    return 0 if report.get("status") != "error" else 1


if __name__ == "__main__":
    raise SystemExit(main())
