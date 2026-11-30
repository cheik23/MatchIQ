from __future__ import annotations

"""Budget SQLite local pour empêcher les appels StrikerAPI non maîtrisés."""

import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Dernier solde réellement observé dans le terminal le 29/10/2026.
INITIAL_OBSERVED_BALANCE = 499

# Politique MatchIQ : ces plafonds sont internes, pas ceux du fournisseur.
MONTHLY_CAP = 300
DAILY_CAP = 15
PROVIDER_RESERVE = 100
PROVIDER_MONTHLY_ALLOWANCE = 500


class StrikerBudgetExceeded(RuntimeError):
    """Un appel dépasserait le budget de sécurité MatchIQ."""


def _now():
    return datetime.now(timezone.utc)


def _keys(now=None):
    now = now or _now()
    return now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")


def _connect(db_path):
    conn = sqlite3.connect(str(Path(db_path)), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _ensure(conn, now=None):
    now = now or _now()
    month, _ = _keys(now)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS matchiq_strikerapi_budget_state (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            month_key TEXT NOT NULL,
            known_remaining INTEGER NOT NULL,
            monthly_cap INTEGER NOT NULL,
            daily_cap INTEGER NOT NULL,
            provider_reserve INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            balance_source TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS matchiq_strikerapi_budget_calls (
            reservation_id TEXT PRIMARY KEY,
            month_key TEXT NOT NULL,
            day_key TEXT NOT NULL,
            tool TEXT NOT NULL,
            cache_key TEXT NOT NULL,
            estimated_credits INTEGER NOT NULL,
            charged_credits INTEGER,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            finished_at TEXT,
            provider_remaining INTEGER,
            error_http_status INTEGER,
            error_message TEXT
        )
    """)

    # Migration additive des bases existantes : aucun enregistrement n'est supprimé.
    existing_call_columns = {
        row["name"] for row in conn.execute(
            "PRAGMA table_info(matchiq_strikerapi_budget_calls)"
        )
    }
    if "error_http_status" not in existing_call_columns:
        conn.execute(
            "ALTER TABLE matchiq_strikerapi_budget_calls ADD COLUMN error_http_status INTEGER"
        )
    if "error_message" not in existing_call_columns:
        conn.execute(
            "ALTER TABLE matchiq_strikerapi_budget_calls ADD COLUMN error_message TEXT"
        )

    row = conn.execute("""
        SELECT * FROM matchiq_strikerapi_budget_state WHERE singleton=1
    """).fetchone()

    if row is None:
        conn.execute("""
            INSERT INTO matchiq_strikerapi_budget_state
                (singleton, month_key, known_remaining, monthly_cap,
                 daily_cap, provider_reserve, updated_at, balance_source)
            VALUES (1, ?, ?, ?, ?, ?, ?, ?)
        """, (
            month,
            INITIAL_OBSERVED_BALANCE,
            MONTHLY_CAP,
            DAILY_CAP,
            PROVIDER_RESERVE,
            now.isoformat(),
            "dernier solde observé : réponse StrikerAPI avec 499 crédits restants",
        ))
    elif row["month_key"] != month:
        # La source annonce un forfait mensuel de 500 crédits.
        # Le cache/compteur local repart à zéro, avec une réserve conservée.
        conn.execute("""
            UPDATE matchiq_strikerapi_budget_state
            SET month_key=?, known_remaining=?, updated_at=?, balance_source=?
            WHERE singleton=1
        """, (
            month,
            PROVIDER_MONTHLY_ALLOWANCE,
            now.isoformat(),
            "réinitialisation mensuelle supposée à 500 crédits",
        ))


def _snapshot_conn(conn, now=None):
    now = now or _now()
    month, day = _keys(now)
    state = conn.execute("""
        SELECT * FROM matchiq_strikerapi_budget_state WHERE singleton=1
    """).fetchone()

    month_spent = conn.execute("""
        SELECT COALESCE(SUM(COALESCE(charged_credits, estimated_credits)), 0)
        FROM matchiq_strikerapi_budget_calls
        WHERE month_key=? AND status IN ('pending', 'success', 'unknown', 'failed_charged')
    """, (month,)).fetchone()[0]

    day_spent = conn.execute("""
        SELECT COALESCE(SUM(COALESCE(charged_credits, estimated_credits)), 0)
        FROM matchiq_strikerapi_budget_calls
        WHERE day_key=? AND status IN ('pending', 'success', 'unknown', 'failed_charged')
    """, (day,)).fetchone()[0]

    known = int(state["known_remaining"])
    month_left = max(0, int(state["monthly_cap"]) - int(month_spent))
    day_left = max(0, int(state["daily_cap"]) - int(day_spent))
    provider_left_after_reserve = max(
        0, known - int(state["provider_reserve"])
    )
    spendable = min(month_left, day_left, provider_left_after_reserve)

    recent_rows = conn.execute("""
        SELECT tool, estimated_credits, charged_credits, status, created_at,
               finished_at, provider_remaining, error_http_status, error_message
        FROM matchiq_strikerapi_budget_calls
        ORDER BY created_at DESC LIMIT 12
    """).fetchall()
    recent_calls = [dict(row) for row in recent_rows]

    return {
        "month": month,
        "day_utc": day,
        "known_provider_balance": known,
        "balance_source": state["balance_source"],
        "spent_by_matchiq_this_month": int(month_spent),
        "monthly_local_cap": int(state["monthly_cap"]),
        "spent_by_matchiq_today": int(day_spent),
        "daily_local_cap": int(state["daily_cap"]),
        "provider_reserve": int(state["provider_reserve"]),
        "estimated_monthly_room": month_left,
        "estimated_daily_room": day_left,
        "room_above_provider_reserve": provider_left_after_reserve,
        "spendable_now": int(spendable),
        "recent_calls": recent_calls,
        "updated_at": state["updated_at"],
    }


def snapshot(db_path):
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure(conn)
        result = _snapshot_conn(conn)
        conn.commit()
        return result



def _retry_block_from_row(row, now=None, *, allow_retry=False):
    """Retourne un blocage anti-répétition calculé depuis le dernier appel exact."""
    if row is None:
        return None
    now = now or _now()
    status = str(row["status"] or "")
    http_status = row["error_http_status"]

    # Une requête pendante ne peut jamais être doublée, même avec force.
    if status == "pending":
        cooldown = 120
        stamp_value = row["created_at"]
    else:
        if allow_retry:
            return None
        if status not in {"unknown", "failed_charged", "failed_refunded"}:
            return None
        try:
            http_status = int(http_status) if http_status is not None else None
        except (TypeError, ValueError, OverflowError):
            http_status = None
        if http_status == 429:
            cooldown = 3600
        elif http_status in {401, 403}:
            cooldown = 3600
        elif http_status is not None and 500 <= http_status <= 599:
            cooldown = 300
        else:
            cooldown = 900
        stamp_value = row["finished_at"] or row["created_at"]

    try:
        stamp = datetime.fromisoformat(str(stamp_value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = (now.astimezone(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        # Horodatage inexploitable : bloquer brièvement plutôt que risquer une boucle.
        age = 0

    if age < 0:
        age = 0
    remaining = int(max(0, cooldown - age))
    if remaining <= 0:
        return None
    return {
        "blocked": True,
        "tool": row["tool"],
        "status": status,
        "http_status": http_status,
        "retry_after_seconds": remaining,
        "last_call_at": stamp_value,
        "message": (
            "Anti-répétition MatchIQ : cette requête identique a déjà été lancée "
            "ou a échoué récemment. Aucun nouvel appel réseau n'a été effectué."
        ),
    }


def retry_block(db_path, *, tool: str, cache_key: str, now=None):
    """Diagnostic en lecture seule du délai avant répétition d'une même requête."""
    try:
        with _connect(db_path) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='matchiq_strikerapi_budget_calls'"
            ).fetchone()
            if not exists:
                return None
            row = conn.execute("""
                SELECT tool, status, created_at, finished_at,
                       error_http_status, error_message
                FROM matchiq_strikerapi_budget_calls
                WHERE tool=? AND cache_key=?
                ORDER BY created_at DESC LIMIT 1
            """, (tool, cache_key)).fetchone()
    except sqlite3.Error:
        # Fail closed : ne pas supposer qu'une tentative est sûre si l'historique est illisible.
        return {
            "blocked": True, "tool": tool, "status": "history_unavailable",
            "retry_after_seconds": None,
            "message": "Historique anti-répétition indisponible ; aucun appel externe autorisé.",
        }
    return _retry_block_from_row(row, now)

def reserve(db_path, *, tool: str, cache_key: str, estimated_credits: int, allow_retry: bool = False):
    now = _now()
    month, day = _keys(now)
    cost = int(estimated_credits)

    if cost < 1 or cost > 10:
        raise StrikerBudgetExceeded(
            "Coût estimé invalide : aucun appel n'a été autorisé."
        )

    reservation_id = uuid.uuid4().hex

    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure(conn, now)

        # Contrôle atomique sous BEGIN IMMEDIATE : empêche deux requêtes
        # identiques simultanées et impose un délai après une erreur récente.
        previous = conn.execute("""
            SELECT tool, status, created_at, finished_at,
                   error_http_status, error_message
            FROM matchiq_strikerapi_budget_calls
            WHERE tool=? AND cache_key=?
            ORDER BY created_at DESC LIMIT 1
        """, (tool, cache_key)).fetchone()
        retry = _retry_block_from_row(previous, now, allow_retry=allow_retry)
        if retry:
            wait = retry.get("retry_after_seconds")
            wait_text = f" Réessaie dans environ {wait} seconde(s)." if wait is not None else ""
            raise StrikerBudgetExceeded(retry["message"] + wait_text)

        status = _snapshot_conn(conn, now)

        if cost > status["spendable_now"]:
            raise StrikerBudgetExceeded(
                f"Appel refusé avant réseau : coût estimé {cost} crédits ; "
                f"budget dépensable actuel {status['spendable_now']} ; "
                f"solde mémorisé {status['known_provider_balance']} ; "
                f"réserve obligatoire {status['provider_reserve']}. "
                "Consulte /api/sources/strikerapi/budget avant de continuer."
            )

        conn.execute("""
            INSERT INTO matchiq_strikerapi_budget_calls
                (reservation_id, month_key, day_key, tool, cache_key,
                 estimated_credits, charged_credits, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, NULL, 'pending', ?)
        """, (
            reservation_id, month, day, tool, cache_key, cost, now.isoformat()
        ))
        conn.commit()

    return reservation_id, status


def finish(
    db_path,
    reservation_id: str,
    *,
    success: bool,
    estimated_credits: int,
    metadata: dict[str, Any],
):
    now = _now()
    metadata = metadata or {}

    actual = metadata.get("credits_used")
    remaining = metadata.get("credits_remaining")

    try:
        actual = int(actual) if actual is not None else None
    except (TypeError, ValueError):
        actual = None

    try:
        remaining = int(remaining) if remaining is not None else None
    except (TypeError, ValueError, OverflowError):
        remaining = None

    http_status = metadata.get("http_status")
    try:
        http_status = int(http_status) if http_status is not None else None
    except (TypeError, ValueError, OverflowError):
        http_status = None

    error_message = metadata.get("error_message")
    if error_message is not None:
        error_message = str(error_message)
        error_message = re.sub(
            r"(?i)(x-api-key|authorization|bearer)\s*[:=]\s*[^\s,;]+",
            r"\1=[REDACTED]", error_message,
        )
        error_message = re.sub(r"\b[A-Za-z0-9_-]{40,}\b", "[REDACTED]", error_message)
        error_message = error_message.replace("\r", " ").replace("\n", " ")[:300]

    if success:
        charged = max(0, actual) if actual is not None else int(estimated_credits)
        status = "success"
    elif actual is not None:
        # L'en-tête fournisseur donne le débit exact même si le contenu métier échoue.
        charged = max(0, actual)
        status = "failed_charged"
    elif http_status is not None and 500 <= http_status <= 599:
        # La documentation StrikerAPI indique que les erreurs serveur sont remboursées.
        charged = 0
        status = "failed_refunded"
    else:
        # 4xx sans en-tête, timeout ou erreur réseau : débit inconnu, prudence conservée.
        charged = int(estimated_credits)
        status = "unknown"

    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure(conn, now)

        row = conn.execute("""
            SELECT estimated_credits FROM matchiq_strikerapi_budget_calls
            WHERE reservation_id=?
        """, (reservation_id,)).fetchone()

        if row is None:
            conn.rollback()
            return

        conn.execute("""
            UPDATE matchiq_strikerapi_budget_calls
            SET charged_credits=?, status=?, finished_at=?,
                provider_remaining=?, error_http_status=?, error_message=?
            WHERE reservation_id=?
        """, (
            charged, status, now.isoformat(), remaining,
            http_status, error_message, reservation_id,
        ))

        state = conn.execute("""
            SELECT known_remaining FROM matchiq_strikerapi_budget_state
            WHERE singleton=1
        """).fetchone()

        if remaining is not None:
            new_balance = max(0, remaining)
            source = "en-tête réel de la dernière réponse StrikerAPI"
        elif actual is not None:
            new_balance = max(0, int(state["known_remaining"]) - charged)
            source = "débit déclaré par l'en-tête StrikerAPI reçu sur une réponse en erreur"
        elif success:
            new_balance = max(0, int(state["known_remaining"]) - charged)
            source = "estimation locale depuis le dernier solde connu"
        elif http_status is not None and 500 <= http_status <= 599:
            new_balance = int(state["known_remaining"])
            source = "erreur serveur HTTP 5xx : remboursement fournisseur documenté"
        else:
            new_balance = int(state["known_remaining"])
            source = "solde précédent conservé ; échec compté prudemment"

        conn.execute("""
            UPDATE matchiq_strikerapi_budget_state
            SET known_remaining=?, updated_at=?, balance_source=?
            WHERE singleton=1
        """, (new_balance, now.isoformat(), source))

        conn.commit()
