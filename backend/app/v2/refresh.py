"""Actualisation des données MatchIQ 2.0 (worker idempotent).

Principes :
- aucune dépense : seules les sources déjà gratuites du projet sont utilisées
  (flux public FPL, consolidation locale des résultats déjà collectés) ;
- aucune collecte à l'ouverture de l'interface : chaque tâche a une fraîcheur
  minimale (`max_age_hours`) et n'est relancée que si elle est périmée ;
- les erreurs d'un fournisseur n'interrompent pas les autres tâches ; elles
  sont enregistrées avec leur message et n'altèrent aucune donnée existante ;
- un verrou empêche deux exécutions simultanées.

Tâches :
- `results`        : consolide dans `historical_matches` les matchs terminés de
                     `matches` qui n'y sont pas encore (aucun appel réseau) ;
- `player_stats`   : met à jour les statistiques individuelles par rencontre
                     depuis le flux public FPL (cache disque avec TTL) ;
- `player_profiles`: recalcule et persiste `player_ratings` à partir des
                     statistiques réellement présentes ;
- `staleness`      : calcule l'âge de chaque source (lecture seule).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

JOB_MIN_INTERVAL_HOURS = {
    "results": 6.0,
    "player_stats": 12.0,
    "player_profiles": 12.0,
}
LOCK_KEY = "refresh:lock"
LOCK_TIMEOUT_MINUTES = 45


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _ensure_state_tables(conn: sqlite3.Connection) -> None:
    """Crée les tables d'état si elles n'existent pas (migration additive)."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS player_sync_state ("
        "source TEXT NOT NULL, job_key TEXT NOT NULL, last_success_at TEXT NOT NULL, "
        "last_status TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', "
        "PRIMARY KEY(source, job_key))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS matchiq_source_sync_status ("
        "source TEXT PRIMARY KEY, last_attempt TEXT, last_success TEXT, "
        "status TEXT NOT NULL DEFAULT 'never_run', message TEXT, "
        "rows_received INTEGER NOT NULL DEFAULT 0, rows_added INTEGER NOT NULL DEFAULT 0, "
        "rows_updated INTEGER NOT NULL DEFAULT 0, rows_skipped INTEGER NOT NULL DEFAULT 0)"
    )
    conn.commit()


def last_success(conn: sqlite3.Connection, job_key: str) -> str | None:
    if _has_table(conn, "player_sync_state"):
        row = conn.execute(
            "SELECT last_success_at FROM player_sync_state WHERE source='matchiq_v2' AND job_key=?",
            (job_key,),
        ).fetchone()
        if row is not None:
            return row[0]
    if _has_table(conn, "matchiq_source_sync_status"):
        row = conn.execute(
            "SELECT last_success FROM matchiq_source_sync_status WHERE source=?",
            (job_key,),
        ).fetchone()
        if row is not None and row[0]:
            return row[0]
    # Un import massif déjà journalisé vaut preuve de fraîcheur.
    if job_key == "player_stats" and _has_table(conn, "ingestion_runs"):
        row = conn.execute(
            "SELECT MAX(finished_at) FROM ingestion_runs WHERE source='fpl' "
            "AND status IN ('success','partial')"
        ).fetchone()
        if row is not None and row[0]:
            return row[0]
    return None


def staleness(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, Any]:
    """Âge réel de chaque jeu de données (aucun appel réseau)."""
    now = now or datetime.now(timezone.utc)
    report: dict[str, Any] = {}
    for job, interval in JOB_MIN_INTERVAL_HOURS.items():
        stamp = last_success(conn, job)
        parsed = _parse(stamp)
        age_hours = round((now - parsed).total_seconds() / 3600.0, 2) if parsed else None
        report[job] = {
            "last_success": stamp,
            "age_hours": age_hours,
            "max_age_hours": interval,
            "stale": (age_hours is None or age_hours > interval),
        }
    def _count(table: str) -> int | None:
        if not _has_table(conn, table):
            return None
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    last_observed = None
    if _has_table(conn, "player_match_stats"):
        last_observed = conn.execute("SELECT MAX(observed_at) FROM player_match_stats").fetchone()[0]
    report["data"] = {
        "historical_matches": _count("historical_matches"),
        "matches": _count("matches"),
        "player_match_stats": _count("player_match_stats"),
        "player_ratings": _count("player_ratings"),
        "last_player_stat_observed": last_observed,
    }
    return report


def _record(conn: sqlite3.Connection, job: str, status: str, message: str, details: dict) -> None:
    stamp = _now()
    conn.execute(
        "INSERT INTO player_sync_state(source, job_key, last_success_at, last_status, details_json) "
        "VALUES ('matchiq_v2', ?, ?, ?, ?) "
        "ON CONFLICT(source, job_key) DO UPDATE SET "
        "last_success_at=CASE WHEN excluded.last_status='success' "
        "THEN excluded.last_success_at ELSE player_sync_state.last_success_at END, "
        "last_status=excluded.last_status, details_json=excluded.details_json",
        (job, stamp, status, json.dumps({"message": message, **details}, ensure_ascii=False)),
    )
    conn.execute(
        "INSERT INTO matchiq_source_sync_status(source, last_attempt, last_success, status, message, "
        "rows_received, rows_added, rows_updated, rows_skipped) VALUES (?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(source) DO UPDATE SET last_attempt=excluded.last_attempt, "
        "last_success=COALESCE(excluded.last_success, matchiq_source_sync_status.last_success), "
        "status=excluded.status, message=excluded.message, rows_received=excluded.rows_received, "
        "rows_added=excluded.rows_added, rows_updated=excluded.rows_updated, "
        "rows_skipped=excluded.rows_skipped",
        (
            job, stamp, stamp if status == "success" else None, status, message,
            details.get("seen", 0), details.get("added", 0),
            details.get("updated", 0), details.get("skipped", 0),
        ),
    )
    conn.commit()


def _acquire_lock(conn: sqlite3.Connection, now: datetime) -> bool:
    _ensure_state_tables(conn)
    row = conn.execute(
        "SELECT details_json, last_status FROM player_sync_state "
        "WHERE source='matchiq_v2' AND job_key=?",
        (LOCK_KEY,),
    ).fetchone()
    if row is not None and str(row[1] or "") == "running":
        try:
            details = json.loads(row[0] or "{}")
        except (TypeError, ValueError):
            details = {}
        started = _parse(details.get("started_at"))
        if started and (now - started) < timedelta(minutes=LOCK_TIMEOUT_MINUTES):
            return False
    conn.execute(
        "INSERT INTO player_sync_state(source, job_key, last_success_at, last_status, details_json) "
        "VALUES ('matchiq_v2', ?, ?, 'running', ?) "
        "ON CONFLICT(source, job_key) DO UPDATE SET last_status='running', "
        "details_json=excluded.details_json",
        (LOCK_KEY, now.isoformat(), json.dumps({"started_at": now.isoformat()})),
    )
    conn.commit()
    return True


def _release_lock(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE player_sync_state SET last_status='idle', details_json='{}' "
        "WHERE source='matchiq_v2' AND job_key=?",
        (LOCK_KEY,),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Tâches
# ---------------------------------------------------------------------------
def _history_id(row: sqlite3.Row) -> str:
    """Identifiant déterministe d'un résultat consolidé.

    `historical_matches.id` est une clé primaire TEXT que SQLite accepte NULL :
    l'ancien `job_results` insérait sans identifiant. La clé ci-dessous rend
    l'insertion reproductible et empêche un second passage de créer un doublon.
    """
    stable = "|".join(
        (
            str(row["competition"] or "").casefold().strip(),
            str(row["kickoff"] or "")[:10],
            str(row["home_team"] or "").casefold().strip(),
            str(row["away_team"] or "").casefold().strip(),
        )
    )
    return "consolidated:" + hashlib.sha1(stable.encode("utf-8")).hexdigest()[:24]


def backfill_history_ids(conn: sqlite3.Connection) -> dict[str, int]:
    """Attribue un identifiant aux résultats consolidés qui n'en ont pas.

    Réparation additive et idempotente : aucune ligne, aucun score et aucune
    provenance n'est modifié ; seul `id` passe de NULL à une valeur stable.
    """
    rows = conn.execute(
        "SELECT rowid, competition, home_team, away_team, kickoff "
        "FROM historical_matches WHERE id IS NULL"
    ).fetchall()
    fixed = 0
    for row in rows:
        candidate = _history_id(row)
        suffix = 0
        while conn.execute(
            "SELECT 1 FROM historical_matches WHERE id=?", (candidate,)
        ).fetchone() is not None:
            suffix += 1
            candidate = f"{_history_id(row)}:{suffix}"
        conn.execute(
            "UPDATE historical_matches SET id=? WHERE rowid=? AND id IS NULL",
            (candidate, row["rowid"]),
        )
        fixed += conn.execute("SELECT changes()").fetchone()[0]
    if fixed:
        conn.commit()
    return {"missing": len(rows), "fixed": fixed}


def job_results(conn: sqlite3.Connection, *, dry_run: bool = False) -> dict[str, Any]:
    """Consolide les résultats terminés de `matches` vers `historical_matches`.

    Aucun appel réseau : on ne fait que rendre exploitable ce que le projet a
    déjà collecté. Les doublons sont détectés sur (compétition, jour, équipes).
    """
    if not dry_run:
        # Répare les lignes créées avant l'ajout d'identifiants (204 constatées).
        backfill_history_ids(conn)
    rows = conn.execute(
        "SELECT id, competition, home_team, away_team, kickoff, home_score, away_score, data_source "
        "FROM matches WHERE home_score IS NOT NULL AND away_score IS NOT NULL"
    ).fetchall()
    existing = {
        (str(r[0]).casefold(), str(r[1])[:10], str(r[2]).casefold(), str(r[3]).casefold())
        for r in conn.execute(
            "SELECT competition, kickoff, home_team, away_team FROM historical_matches"
        )
    }
    added = skipped = 0
    for row in rows:
        key = (
            str(row["competition"] or "").casefold(),
            str(row["kickoff"] or "")[:10],
            str(row["home_team"] or "").casefold(),
            str(row["away_team"] or "").casefold(),
        )
        if key in existing:
            skipped += 1
            continue
        if not dry_run:
            conn.execute(
                "INSERT INTO historical_matches(id, competition, home_team, away_team, kickoff, "
                "home_score, away_score, data_source, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    _history_id(row), row["competition"], row["home_team"], row["away_team"],
                    row["kickoff"], int(row["home_score"]), int(row["away_score"]),
                    f"consolidated:{row['data_source'] or 'matches'}", _now(),
                ),
            )
        existing.add(key)
        added += 1
    if not dry_run:
        conn.commit()
    return {"seen": len(rows), "added": added, "skipped": skipped,
            "message": f"{added} résultat(s) consolidé(s), {skipped} déjà présent(s)."}


def job_player_stats(conn: sqlite3.Connection, *, dry_run: bool = False,
                     db_path: str | None = None) -> dict[str, Any]:
    """Met à jour les statistiques par rencontre (flux public FPL)."""
    if dry_run:
        return {"seen": 0, "added": 0, "message": "dry-run : aucun appel réseau effectué."}
    if not db_path:
        return {"seen": 0, "added": 0, "status": "error",
                "message": "Chemin de base indisponible : import joueurs non exécuté."}
    from scripts.matchiq_v2_player_import import run as import_run

    summary = import_run(
        __import__("pathlib").Path(db_path),
        cache_dir=__import__("pathlib").Path("backend/.cache/fpl"),
        max_players=0,
        delay=0.1,
        refresh=False,
        dry_run=False,
        max_age_hours=JOB_MIN_INTERVAL_HOURS["player_stats"],
    )
    return {
        "seen": summary["history_rows_written"],
        "added": summary["history_rows_written"],
        "message": (
            f"{summary['histories_fetched']} historiques lus, "
            f"{summary['history_rows_written']} lignes de match, "
            f"{summary['rows_linked_to_match']} rattachées à une rencontre."
        ),
        "summary": summary,
    }


def job_player_profiles(conn: sqlite3.Connection, *, dry_run: bool = False,
                        as_of: str | None = None) -> dict[str, Any]:
    """Recalcule `player_ratings` pour les joueurs disposant de statistiques."""
    from backend.app.v2.player_intelligence import build_profile, persist_profiles

    as_of = as_of or _now()
    keys = [
        r[0] for r in conn.execute(
            "SELECT DISTINCT player_key FROM player_match_stats"
        )
    ]
    profiles = []
    for key in keys:
        profile = build_profile(conn, key, as_of)
        if profile is not None and profile.season.minutes > 0:
            profiles.append(profile)
    if dry_run:
        return {"seen": len(keys), "added": 0,
                "message": f"dry-run : {len(profiles)} profil(s) calculable(s)."}
    written = persist_profiles(conn, profiles)
    return {"seen": len(keys), "added": written,
            "message": f"{written} profil(s) persisté(s) sur {len(keys)} joueur(s) avec statistiques."}


JOBS: dict[str, Callable[..., dict[str, Any]]] = {
    "results": job_results,
    "player_profiles": job_player_profiles,
    "player_stats": job_player_stats,
}


def run_refresh(
    conn: sqlite3.Connection,
    *,
    jobs: list[str] | None = None,
    dry_run: bool = False,
    force: bool = False,
    db_path: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Exécute les tâches demandées, en sautant celles encore fraîches."""
    now = now or datetime.now(timezone.utc)
    selected = jobs or list(JOBS)
    if not dry_run:
        _ensure_state_tables(conn)
    result: dict[str, Any] = {"started_at": now.isoformat(), "dry_run": dry_run, "jobs": {}}
    status = staleness(conn, now=now)

    pending = [
        job for job in selected
        if force or status.get(job, {}).get("stale") or dry_run
    ]
    if not pending:
        result["skipped_reason"] = "all_fresh"
        return result
    if not dry_run and not _acquire_lock(conn, now):
        result["skipped_reason"] = "locked"
        return result

    try:
        for job in pending:
            handler = JOBS.get(job)
            if handler is None:
                result["jobs"][job] = {"status": "error", "message": "tâche inconnue"}
                continue
            try:
                kwargs: dict[str, Any] = {"dry_run": dry_run}
                if job == "player_stats":
                    kwargs["db_path"] = db_path
                outcome = handler(conn, **kwargs)
                state = outcome.get("status", "success")
                if not dry_run and state != "error":
                    _record(conn, job, state, outcome.get("message", ""), outcome)
                result["jobs"][job] = {"status": state, **outcome}
            except Exception as exc:  # noqa: BLE001 - on consigne, on ne masque pas
                message = f"{type(exc).__name__}: {str(exc)[:300]}"
                if not dry_run:
                    _record(conn, job, "error", message, {})
                result["jobs"][job] = {"status": "error", "message": message}
    finally:
        if not dry_run:
            _release_lock(conn)

    result["finished_at"] = _now()
    result["staleness"] = staleness(conn)
    return result
