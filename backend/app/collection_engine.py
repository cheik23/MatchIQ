"""Moteur de collecte brut isolé de la base analytique MatchIQ.

Les observations restent en staging avec provenance, horodatage, licence,
identifiant fournisseur et empreinte du contenu. Aucune fusion automatique
dans les tables canoniques n'est effectuée ici.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Iterable


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_staging_path() -> Path:
    configured = os.getenv("MATCHIQ_STAGING_DB")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return state_home / "matchiq" / "collection-staging.sqlite3"


@dataclass(frozen=True)
class Observation:
    dataset: str
    external_id: str
    source_url: str
    payload: Any
    retrieved_at: str | None = None


@dataclass(frozen=True)
class IngestCounts:
    seen: int
    inserted: int
    duplicates: int


class StagingStore:
    """Stockage SQLite indépendant : ne jamais pointer vers matchiq.sqlite3."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or default_staging_path()).expanduser().resolve()
        default_primary = Path(__file__).resolve().parents[1] / "matchiq.sqlite3"
        primary_db = Path(
            os.getenv("MATCHIQ_DB_PATH", str(default_primary))
        ).expanduser().resolve()
        if self.path == primary_db:
            raise ValueError(
                "La base de staging ne peut pas être la base principale MatchIQ."
            )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 20000")
        return conn

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS collection_runs (
                    run_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    license_id TEXT NOT NULL,
                    attribution TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    records_seen INTEGER NOT NULL DEFAULT 0,
                    records_inserted INTEGER NOT NULL DEFAULT 0,
                    records_duplicated INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS raw_observations (
                    observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    dataset TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    license_id TEXT NOT NULL,
                    attribution TEXT NOT NULL,
                    retrieved_at TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    first_run_id TEXT NOT NULL REFERENCES collection_runs(run_id),
                    last_seen_run_id TEXT NOT NULL REFERENCES collection_runs(run_id),
                    last_seen_at TEXT NOT NULL,
                    UNIQUE(source, dataset, external_id, payload_sha256)
                );

                CREATE INDEX IF NOT EXISTS ix_raw_observations_lookup
                    ON raw_observations(source, dataset, external_id, retrieved_at);
                CREATE INDEX IF NOT EXISTS ix_raw_observations_run
                    ON raw_observations(first_run_id);

                CREATE TABLE IF NOT EXISTS collection_checkpoints (
                    source TEXT NOT NULL,
                    dataset TEXT NOT NULL,
                    scope_key TEXT NOT NULL,
                    checkpoint_value TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(source, dataset, scope_key)
                );
                """
            )

    def start_run(
        self,
        *,
        source: str,
        source_url: str,
        license_id: str,
        attribution: str,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        run_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO collection_runs
                    (run_id, source, source_url, license_id, attribution,
                     started_at, status, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, 'running', ?)
                """,
                (
                    run_id, source, source_url, license_id, attribution,
                    utc_now(),
                    json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True),
                ),
            )
        return run_id

    @staticmethod
    def _serialize(payload: Any) -> tuple[str, str]:
        try:
            payload_json = json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Payload non sérialisable en JSON strict: {exc}") from exc
        digest = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        return payload_json, digest

    def save_observations(
        self,
        run_id: str,
        *,
        source: str,
        license_id: str,
        attribution: str,
        observations: Iterable[Observation],
    ) -> IngestCounts:
        seen = inserted = duplicates = 0
        now = utc_now()
        with self._connect() as conn:
            run = conn.execute(
                "SELECT source, status FROM collection_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run is None or run["status"] != "running":
                raise ValueError("Run de collecte absent ou déjà terminé.")
            if run["source"] != source:
                raise ValueError("La source des observations ne correspond pas au run.")

            conn.execute("BEGIN IMMEDIATE")
            for observation in observations:
                seen += 1
                dataset = str(observation.dataset).strip()
                external_id = str(observation.external_id).strip()
                source_url = str(observation.source_url).strip()
                if not dataset or not external_id or not source_url:
                    raise ValueError("dataset, external_id et source_url sont obligatoires.")
                payload_json, digest = self._serialize(observation.payload)
                retrieved_at = observation.retrieved_at or now
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO raw_observations
                        (source, dataset, external_id, source_url, license_id,
                         attribution, retrieved_at, payload_sha256, payload_json,
                         first_run_id, last_seen_run_id, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source, dataset, external_id, source_url, license_id,
                        attribution, retrieved_at, digest, payload_json,
                        run_id, run_id, now,
                    ),
                )
                if cursor.rowcount == 1:
                    inserted += 1
                else:
                    duplicates += 1
                    conn.execute(
                        """
                        UPDATE raw_observations
                        SET last_seen_run_id = ?, last_seen_at = ?
                        WHERE source = ? AND dataset = ? AND external_id = ?
                          AND payload_sha256 = ?
                        """,
                        (run_id, now, source, dataset, external_id, digest),
                    )

            conn.execute(
                """
                UPDATE collection_runs
                SET records_seen = records_seen + ?,
                    records_inserted = records_inserted + ?,
                    records_duplicated = records_duplicated + ?
                WHERE run_id = ?
                """,
                (seen, inserted, duplicates, run_id),
            )
        return IngestCounts(seen=seen, inserted=inserted, duplicates=duplicates)

    def has_observation(self, *, source: str, dataset: str, external_id: str) -> bool:
        """Indique si au moins une version brute de cet enregistrement est déjà en staging."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM raw_observations
                WHERE source = ? AND dataset = ? AND external_id = ?
                LIMIT 1
                """,
                (source, dataset, external_id),
            ).fetchone()
        return row is not None

    def set_checkpoint(
        self, *, source: str, dataset: str, scope_key: str, value: str
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO collection_checkpoints
                    (source, dataset, scope_key, checkpoint_value, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source, dataset, scope_key) DO UPDATE SET
                    checkpoint_value = excluded.checkpoint_value,
                    updated_at = excluded.updated_at
                """,
                (source, dataset, scope_key, value, utc_now()),
            )

    def get_checkpoint(
        self, *, source: str, dataset: str, scope_key: str
    ) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT checkpoint_value FROM collection_checkpoints
                WHERE source = ? AND dataset = ? AND scope_key = ?
                """,
                (source, dataset, scope_key),
            ).fetchone()
        return str(row[0]) if row else None

    def finish_run(
        self, run_id: str, *, status: str = "completed", error: str | None = None
    ) -> None:
        if status not in {"completed", "partial", "failed"}:
            raise ValueError("Statut de run invalide.")
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE collection_runs
                SET finished_at = ?, status = ?, error = ?
                WHERE run_id = ? AND status = 'running'
                """,
                (utc_now(), status, error, run_id),
            )

    def run_summary(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM collection_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return dict(row) if row else None

    def counts(self) -> dict[str, int]:
        with self._connect() as conn:
            observations = conn.execute(
                "SELECT COUNT(*) FROM raw_observations"
            ).fetchone()[0]
            runs = conn.execute("SELECT COUNT(*) FROM collection_runs").fetchone()[0]
        return {"observations": int(observations), "runs": int(runs)}
