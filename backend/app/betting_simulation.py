from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import uuid
import re
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(tags=["MatchIQ · paris simulés"])
DEFAULT_CAPITAL = 1000.0
OLLAMA_BASE_URL = os.environ.get("MATCHIQ_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("MATCHIQ_OLLAMA_MODEL", "qwen3:14b")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@contextmanager
def _db(request: Request):
    path = Path(request.app.state.db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    try:
        ensure_schema(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Add only new simulation tables; existing MatchIQ tables are untouched."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS matchiq_simulation_wallet (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            initial_balance REAL NOT NULL,
            available_balance REAL NOT NULL,
            currency TEXT NOT NULL DEFAULT 'EUR',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS matchiq_simulation_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS matchiq_manual_odds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id TEXT,
            match_title TEXT NOT NULL,
            competition TEXT,
            home_team TEXT,
            away_team TEXT,
            kickoff TEXT,
            bookmaker TEXT NOT NULL DEFAULT 'Winamax',
            market TEXT NOT NULL,
            selection TEXT NOT NULL,
            line TEXT,
            decimal_odd REAL NOT NULL CHECK (decimal_odd > 1.0),
            captured_at TEXT NOT NULL,
            note TEXT,
            source TEXT NOT NULL DEFAULT 'manual'
        );
        CREATE INDEX IF NOT EXISTS idx_matchiq_manual_odds_match
            ON matchiq_manual_odds(match_id, captured_at DESC);
        CREATE TABLE IF NOT EXISTS matchiq_simulation_bets (
            bet_id TEXT PRIMARY KEY,
            legacy_key TEXT UNIQUE,
            placed_at TEXT NOT NULL,
            stake REAL NOT NULL CHECK (stake > 0),
            total_odds REAL NOT NULL CHECK (total_odds > 1.0),
            potential_return REAL NOT NULL,
            payout REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            settled_at TEXT,
            is_legacy INTEGER NOT NULL DEFAULT 0,
            legacy_status TEXT,
            note TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_matchiq_simulation_bets_placed
            ON matchiq_simulation_bets(placed_at DESC);
        CREATE INDEX IF NOT EXISTS idx_matchiq_simulation_bets_status
            ON matchiq_simulation_bets(status);
        CREATE TABLE IF NOT EXISTS matchiq_simulation_selections (
            selection_id INTEGER PRIMARY KEY AUTOINCREMENT,
            bet_id TEXT NOT NULL REFERENCES matchiq_simulation_bets(bet_id),
            ordinal INTEGER NOT NULL,
            match_id TEXT,
            match_title TEXT NOT NULL,
            competition TEXT,
            kickoff TEXT,
            bookmaker TEXT,
            odds_source TEXT,
            odds_capture_id INTEGER,
            market TEXT NOT NULL,
            selection TEXT NOT NULL,
            line TEXT,
            decimal_odd REAL NOT NULL CHECK (decimal_odd > 1.0),
            status TEXT NOT NULL DEFAULT 'pending',
            settled_at TEXT,
            result_note TEXT,
            model_probability REAL,
            analysis_context_json TEXT,
            UNIQUE(bet_id, ordinal)
        );
        CREATE INDEX IF NOT EXISTS idx_matchiq_simulation_selections_bet
            ON matchiq_simulation_selections(bet_id, ordinal);
        CREATE INDEX IF NOT EXISTS idx_matchiq_simulation_selections_match
            ON matchiq_simulation_selections(match_id);
        CREATE TABLE IF NOT EXISTS matchiq_simulation_wallet_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            amount REAL NOT NULL,
            balance_after REAL NOT NULL,
            bet_id TEXT,
            created_at TEXT NOT NULL,
            details_json TEXT
        );
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS matchiq_manual_odds_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            odds_id INTEGER NOT NULL,
            old_decimal_odd REAL NOT NULL,
            new_decimal_odd REAL NOT NULL,
            old_note TEXT,
            new_note TEXT,
            reason TEXT NOT NULL,
            changed_at TEXT NOT NULL
        )
    """)
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_matchiq_manual_odds_revisions_id
                    ON matchiq_manual_odds_revisions(odds_id, changed_at DESC)""")
    stamp = _now()
    conn.execute("""
        INSERT OR IGNORE INTO matchiq_simulation_wallet
            (id, initial_balance, available_balance, currency, created_at, updated_at)
        VALUES (1, ?, ?, 'EUR', ?, ?)
    """, (DEFAULT_CAPITAL, DEFAULT_CAPITAL, stamp, stamp))


class ManualOddsInput(BaseModel):
    match_id: str | None = None
    match_title: str = Field(min_length=2, max_length=300)
    competition: str | None = Field(default=None, max_length=200)
    home_team: str | None = Field(default=None, max_length=150)
    away_team: str | None = Field(default=None, max_length=150)
    kickoff: str | None = Field(default=None, max_length=80)
    bookmaker: Literal["Winamax"] = "Winamax"
    market: str = Field(min_length=2, max_length=120)
    selection: str = Field(min_length=1, max_length=200)
    line: str | None = Field(default=None, max_length=80)
    decimal_odd: float = Field(gt=1.0, le=1000.0)
    note: str | None = Field(default=None, max_length=1000)


class ManualOddsUpdateInput(BaseModel):
    decimal_odd: float = Field(gt=1.0, le=1000.0)
    note: str | None = Field(default=None, max_length=1000)
    reason: str = Field(default="Correction de saisie", min_length=2, max_length=300)


class SelectionInput(BaseModel):
    match_id: str | None = None
    match_title: str = Field(min_length=2, max_length=300)
    competition: str | None = Field(default=None, max_length=200)
    kickoff: str | None = Field(default=None, max_length=80)
    bookmaker: str | None = Field(default=None, max_length=80)
    odds_source: str | None = Field(default=None, max_length=100)
    odds_capture_id: int | None = None
    market: str = Field(default="Marché non précisé", min_length=1, max_length=120)
    selection: str = Field(min_length=1, max_length=200)
    line: str | None = Field(default=None, max_length=80)
    odd: float = Field(gt=1.0, le=1000.0)
    model_probability: float | None = Field(default=None, ge=0.0, le=1.0)
    analysis_context: dict[str, Any] | None = None


class PlaceBetInput(BaseModel):
    stake: float = Field(gt=0.0, le=100000.0)
    selections: list[SelectionInput] = Field(min_length=1, max_length=30)
    note: str | None = Field(default=None, max_length=1000)


class SettleSelectionInput(BaseModel):
    status: Literal["won", "lost", "void"]
    note: str | None = Field(default=None, max_length=1000)


class LegacyImportInput(BaseModel):
    bankroll: float = Field(default=DEFAULT_CAPITAL, ge=0.0, le=10000000.0)
    bets: list[dict[str, Any]] = Field(default_factory=list, max_length=10000)


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM matchiq_simulation_meta WHERE key=?", (key,)
    ).fetchone()
    return str(row["value"]) if row else None


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("""
        INSERT INTO matchiq_simulation_meta(key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
    """, (key, value, _now()))


def _status_label(status: str) -> str:
    return {
        "pending": "En cours", "won": "Gagné", "lost": "Perdu",
        "void": "Remboursé / annulé", "unknown": "Résultat historique global",
        "skipped": "Sans incidence après perte",
    }.get(status, status)


def _serialize_bets(conn: sqlite3.Connection, limit: int = 500) -> list[dict[str, Any]]:
    bets = conn.execute("""
        SELECT * FROM matchiq_simulation_bets
        ORDER BY placed_at DESC, rowid DESC LIMIT ?
    """, (max(1, min(int(limit), 5000)),)).fetchall()
    result: list[dict[str, Any]] = []
    for bet in bets:
        selections = conn.execute("""
            SELECT * FROM matchiq_simulation_selections
            WHERE bet_id=? ORDER BY ordinal
        """, (bet["bet_id"],)).fetchall()
        status = str(bet["status"])
        result.append({
            "id": bet["bet_id"], "date": bet["placed_at"],
            "odds": bet["total_odds"], "stake": bet["stake"],
            "potentialGain": bet["potential_return"], "payout": bet["payout"],
            "status": _status_label(status), "status_code": status,
            "settled_at": bet["settled_at"], "isLegacy": bool(bet["is_legacy"]),
            "legacy_status": bet["legacy_status"], "note": bet["note"],
            "selections": [{
                "id": s["selection_id"], "matchId": s["match_id"],
                "matchTitle": s["match_title"], "competition": s["competition"],
                "kickoff": s["kickoff"], "bookmaker": s["bookmaker"],
                "source": s["odds_source"], "oddsCaptureId": s["odds_capture_id"],
                "market": s["market"], "selection": s["selection"],
                "line": s["line"], "odd": s["decimal_odd"],
                "status": s["status"], "statusLabel": _status_label(str(s["status"])),
                "resultNote": s["result_note"],
                "modelProbability": s["model_probability"],
                "analysisContext": json.loads(s["analysis_context_json"]) if s["analysis_context_json"] else None,
            } for s in selections],
        })
    return result


def _wallet(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM matchiq_simulation_wallet WHERE id=1").fetchone()
    return {
        "initial_balance": float(row["initial_balance"]),
        "available_balance": float(row["available_balance"]),
        "currency": row["currency"],
        "updated_at": row["updated_at"],
    }


def _analytics(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM matchiq_simulation_bets").fetchall()
    settled = [r for r in rows if r["status"] in {"won", "lost", "void"}]
    wins = sum(r["status"] == "won" for r in settled)
    losses = sum(r["status"] == "lost" for r in settled)
    voids = sum(r["status"] == "void" for r in settled)
    pending = [r for r in rows if r["status"] == "pending"]
    staked = sum(float(r["stake"] or 0) for r in settled)
    returned = sum(float(r["payout"] or 0) for r in settled)
    profit = returned - staked
    wallet = _wallet(conn)
    legs = conn.execute("""
        SELECT market, status, COUNT(*) AS n
        FROM matchiq_simulation_selections
        GROUP BY market, status
    """).fetchall()
    by_market: dict[str, dict[str, int]] = {}
    for row in legs:
        if row["status"] not in {"won", "lost", "void"}:
            continue
        item = by_market.setdefault(str(row["market"]), {"won": 0, "lost": 0, "void": 0})
        item[str(row["status"])] = int(row["n"])
    selection_wins = sum(int(r["n"]) for r in legs if r["status"] == "won")
    selection_losses = sum(int(r["n"]) for r in legs if r["status"] == "lost")
    return {
        "total_bets": len(rows), "settled_bets": len(settled),
        "pending_bets": len(pending), "won_bets": wins,
        "lost_bets": losses, "void_bets": voids,
        "win_rate_percent": (wins / (wins + losses) * 100) if wins + losses else None,
        "total_staked_settled": round(staked, 2),
        "total_returned": round(returned, 2), "profit": round(profit, 2),
        "roi_percent": (profit / staked * 100) if staked else None,
        "open_stake": round(sum(float(r["stake"] or 0) for r in pending), 2),
        "available_balance": round(wallet["available_balance"], 2),
        "selection_wins": selection_wins, "selection_losses": selection_losses,
        "selection_results_by_market": by_market,
    }


def _legacy_status(value: Any) -> str:
    text = str(value or "").strip().casefold()
    if text in {"gagné", "gagne", "won", "win"}:
        return "won"
    if text in {"perdu", "lost", "lose"}:
        return "lost"
    if text in {"en cours", "pending", "open"}:
        return "pending"
    if text in {"annulé", "annule", "void", "remboursé", "rembourse"}:
        return "void"
    return "pending"


def import_legacy_data(conn: sqlite3.Connection, bankroll: float, bets: list[dict[str, Any]]) -> dict[str, Any]:
    """Importe une seule fois les anciens tickets avec validation avant calcul du solde."""
    already_migrated = _meta(conn, "legacy_localstorage_v1") is not None
    if already_migrated:
        return {
            "migration_complete": True, "balance_imported": False,
            "imported_count": 0, "already_present_count": len(bets),
            "rejected_count": 0, "received_count": len(bets),
            "legacy_migration_previously_done": True,
        }

    imported = 0
    skipped = 0
    rejected = 0
    normalized: list[dict[str, Any]] = []
    seen_payloads: dict[str, set[str]] = {}
    total_stake = 0.0
    total_wins = 0.0

    for item in bets:
        if not isinstance(item, dict):
            rejected += 1
            continue

        encoded_item = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        raw_id = str(item.get("id") or "").strip()
        if not raw_id:
            raw_id = hashlib.sha256(encoded_item.encode("utf-8")).hexdigest()[:24]
        base_key = "localstorage:" + raw_id
        fingerprint = hashlib.sha256(encoded_item.encode("utf-8")).hexdigest()[:12]
        fingerprints = seen_payloads.setdefault(base_key, set())
        if fingerprint in fingerprints:
            skipped += 1
            continue
        legacy_key = base_key if not fingerprints else base_key + ":" + fingerprint
        if conn.execute(
            "SELECT 1 FROM matchiq_simulation_bets WHERE legacy_key=?", (legacy_key,)
        ).fetchone():
            fingerprints.add(fingerprint)
            skipped += 1
            continue

        try:
            stake = float(item.get("stake", 0))
        except (TypeError, ValueError, OverflowError):
            rejected += 1
            continue
        if not math.isfinite(stake) or stake <= 0 or stake > 100000.0:
            rejected += 1
            continue

        old_selections = item.get("selections")
        if not isinstance(old_selections, list) or not old_selections:
            rejected += 1
            continue
        clean_selections: list[tuple[dict[str, Any], float]] = []
        invalid_selection = False
        for old_selection in old_selections:
            if not isinstance(old_selection, dict):
                invalid_selection = True
                break
            try:
                old_odd = float(old_selection.get("odd", 0))
            except (TypeError, ValueError, OverflowError):
                invalid_selection = True
                break
            if not math.isfinite(old_odd) or old_odd <= 1.0 or old_odd > 1000.0:
                invalid_selection = True
                break
            clean_selections.append((old_selection, old_odd))
        if invalid_selection or not clean_selections:
            rejected += 1
            continue

        try:
            total_odds = float(item.get("odds", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            total_odds = 0.0
        if not math.isfinite(total_odds) or total_odds <= 1.0:
            total_odds = math.prod(odd for _, odd in clean_selections)
        if not math.isfinite(total_odds) or total_odds <= 1.0 or total_odds > 1e12:
            rejected += 1
            continue

        try:
            potential = float(item.get("potentialGain", item.get("potential_return", 0)) or 0)
        except (TypeError, ValueError, OverflowError):
            potential = 0.0
        if not math.isfinite(potential) or potential <= 0:
            potential = stake * total_odds
        if not math.isfinite(potential) or potential <= 0:
            rejected += 1
            continue

        status = _legacy_status(item.get("status"))
        normalized.append({
            "legacy_key": legacy_key,
            "item": item,
            "stake": stake,
            "total_odds": total_odds,
            "potential": potential,
            "status": status,
            "selections": clean_selections,
        })
        fingerprints.add(fingerprint)
        total_stake += stake
        if status == "won":
            total_wins += potential

    inferred_initial = max(0.0, float(bankroll) + total_stake - total_wins)
    stamp = _now()
    conn.execute("""
        UPDATE matchiq_simulation_wallet
        SET initial_balance=?, available_balance=?, updated_at=? WHERE id=1
    """, (inferred_initial, float(bankroll), stamp))
    conn.execute("""
        INSERT INTO matchiq_simulation_wallet_events
            (event_type, amount, balance_after, created_at, details_json)
        VALUES ('legacy_import_balance', ?, ?, ?, ?)
    """, (float(bankroll), float(bankroll), stamp,
          json.dumps({"source": "localStorage", "initial_balance_inferred": inferred_initial,
                      "valid_unique_tickets": len(normalized), "rejected_tickets": rejected})))

    for entry in normalized:
        item = entry["item"]
        legacy_key = entry["legacy_key"]
        stake = entry["stake"]
        total_odds = entry["total_odds"]
        potential = entry["potential"]
        status = entry["status"]
        selections = entry["selections"]
        bet_id = "LEGACY-" + hashlib.sha256(legacy_key.encode("utf-8")).hexdigest()[:24]
        placed_at = str(item.get("date") or _now())[:80]
        legacy_status = str(item.get("status") or "Inconnu")[:80]
        payout = potential if status == "won" else (stake if status == "void" else 0.0)
        conn.execute("""
            INSERT INTO matchiq_simulation_bets
            (bet_id, legacy_key, placed_at, stake, total_odds, potential_return,
             payout, status, settled_at, is_legacy, legacy_status, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        """, (bet_id, legacy_key, placed_at, stake, total_odds,
              potential, payout, status, placed_at if status != "pending" else None,
              legacy_status, "Importé depuis l'ancien simulateur localStorage."))

        for ordinal, (selection, odd) in enumerate(selections, 1):
            if status == "pending":
                leg_status = "pending"
            elif len(selections) == 1:
                leg_status = status
            else:
                # L'ancien journal ne précisait pas la sélection perdante d'un combiné.
                leg_status = "unknown"
            title = str(selection.get("matchTitle") or selection.get("match_title") or "Rencontre ancienne")[:300]
            conn.execute("""
                INSERT INTO matchiq_simulation_selections
                (bet_id, ordinal, match_id, match_title, competition, kickoff,
                 bookmaker, odds_source, market, selection, line, decimal_odd, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                bet_id, ordinal,
                str(selection.get("matchId") or selection.get("match_id") or "") or None,
                title, selection.get("competition"), selection.get("kickoff"),
                selection.get("bookmaker"), str(selection.get("source") or "Ancien simulateur")[:100],
                str(selection.get("market") or "Marché non précisé")[:120],
                str(selection.get("selection") or "Sélection ancienne")[:200],
                str(selection.get("line") or "") or None, odd, leg_status,
            ))
        imported += 1

    _set_meta(conn, "legacy_localstorage_v1", _now())
    return {
        "migration_complete": True, "balance_imported": True,
        "imported_count": imported, "already_present_count": skipped,
        "rejected_count": rejected, "received_count": len(bets),
        "legacy_migration_previously_done": False,
    }


def _create_bet(conn: sqlite3.Connection, payload: PlaceBetInput) -> str:
    wallet = _wallet(conn)
    if payload.stake > wallet["available_balance"] + 1e-9:
        raise HTTPException(status_code=409, detail="Solde virtuel insuffisant.")
    seen_match_ids: set[str] = set()
    seen_fixture_descriptors: set[tuple[str, str]] = set()
    seen_capture_ids: set[int] = set()

    def _normalized_capture_text(value: Any) -> str:
        return " ".join(str(value or "").split()).casefold()

    def _normalized_capture_line(value: Any) -> str:
        return _normalized_capture_text(value).replace(",", ".")

    for selection in payload.selections:
        if selection.odds_capture_id is not None:
            capture_id = int(selection.odds_capture_id)

            if capture_id in seen_capture_ids:
                raise HTTPException(
                    status_code=422,
                    detail="Une même capture de cote ne peut pas être utilisée plusieurs fois dans un ticket.",
                )

            capture = conn.execute(
                "SELECT * FROM matchiq_manual_odds WHERE id=?",
                (capture_id,),
            ).fetchone()

            if (
                capture is None
                or _normalized_capture_text(capture["source"]) != "manual"
            ):
                raise HTTPException(
                    status_code=422,
                    detail="La capture de cote manuelle indiquée est introuvable ou invalide.",
                )

            capture_match_id = str(capture["match_id"] or "").strip()
            selection_match_id = str(selection.match_id or "").strip()

            if (
                capture_match_id
                and selection_match_id
                and capture_match_id != selection_match_id
            ):
                raise HTTPException(
                    status_code=422,
                    detail="La capture Winamax ne correspond pas au match sélectionné.",
                )

            if (
                _normalized_capture_text(capture["market"])
                != _normalized_capture_text(selection.market)
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Le marché du ticket ne correspond pas à la capture Winamax.",
                )

            if (
                _normalized_capture_text(capture["selection"])
                != _normalized_capture_text(selection.selection)
            ):
                raise HTTPException(
                    status_code=422,
                    detail="La sélection du ticket ne correspond pas à la capture Winamax.",
                )

            if (
                _normalized_capture_line(capture["line"])
                != _normalized_capture_line(selection.line)
            ):
                raise HTTPException(
                    status_code=422,
                    detail="La ligne du ticket ne correspond pas à la capture Winamax.",
                )

            if not math.isclose(
                float(capture["decimal_odd"]),
                float(selection.odd),
                rel_tol=1e-9,
                abs_tol=1e-9,
            ):
                raise HTTPException(
                    status_code=422,
                    detail="La cote du ticket est différente de la cote Winamax enregistrée.",
                )

            captured_bookmaker = str(capture["bookmaker"] or "Winamax")

            if (
                selection.bookmaker
                and _normalized_capture_text(selection.bookmaker)
                != _normalized_capture_text(captured_bookmaker)
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Le bookmaker du ticket ne correspond pas à la capture.",
                )

            seen_capture_ids.add(capture_id)

            # Complète les informations manquantes depuis la capture d'origine.
            selection.match_id = selection.match_id or capture["match_id"]
            selection.competition = selection.competition or capture["competition"]
            selection.kickoff = selection.kickoff or capture["kickoff"]

            # La provenance est définie par la capture réellement utilisée.
            selection.bookmaker = captured_bookmaker
            selection.odds_source = f"{captured_bookmaker} · saisie manuelle"

        match_id = str(selection.match_id or "").strip()
        if match_id and match_id in seen_match_ids:
            raise HTTPException(
                status_code=422,
                detail="Un combiné ne peut pas contenir plusieurs sélections du même match sans cote Bet Builder fournie par Winamax.",
            )
        if match_id:
            seen_match_ids.add(match_id)
        title_key = _normalize_odds_label(selection.match_title)
        kickoff = _parse_local_datetime(selection.kickoff)
        kickoff_key = kickoff.isoformat(timespec="minutes") if kickoff else ""
        if title_key:
            descriptor = (title_key, kickoff_key)
            if descriptor in seen_fixture_descriptors:
                raise HTTPException(
                    status_code=422,
                    detail="Deux sélections semblent concerner le même match. Une cote combinée Bet Builder explicite serait nécessaire.",
                )
            seen_fixture_descriptors.add(descriptor)
    total_odds = math.prod(float(s.odd) for s in payload.selections)
    if not math.isfinite(total_odds) or total_odds <= 1 or total_odds > 1e12:
        raise HTTPException(status_code=422, detail="Cote totale invalide ou trop élevée.")
    bet_id = "SIM-" + uuid.uuid4().hex[:20].upper()
    stamp = _now()
    potential = payload.stake * total_odds
    conn.execute("""
        INSERT INTO matchiq_simulation_bets
        (bet_id, placed_at, stake, total_odds, potential_return, payout, status, note)
        VALUES (?, ?, ?, ?, ?, 0, 'pending', ?)
    """, (bet_id, stamp, payload.stake, total_odds, potential, payload.note))
    for ordinal, selection in enumerate(payload.selections, 1):
        conn.execute("""
            INSERT INTO matchiq_simulation_selections
            (bet_id, ordinal, match_id, match_title, competition, kickoff,
             bookmaker, odds_source, odds_capture_id, market, selection, line,
             decimal_odd, status, model_probability, analysis_context_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
        """, (
            bet_id, ordinal, selection.match_id, selection.match_title,
            selection.competition, selection.kickoff, selection.bookmaker,
            selection.odds_source, selection.odds_capture_id, selection.market,
            selection.selection, selection.line, selection.odd,
            selection.model_probability,
            json.dumps(selection.analysis_context, ensure_ascii=False) if selection.analysis_context else None,
        ))
    balance_after = wallet["available_balance"] - payload.stake
    conn.execute("""
        UPDATE matchiq_simulation_wallet SET available_balance=?, updated_at=? WHERE id=1
    """, (balance_after, stamp))
    conn.execute("""
        INSERT INTO matchiq_simulation_wallet_events
        (event_type, amount, balance_after, bet_id, created_at, details_json)
        VALUES ('stake_reserved', ?, ?, ?, ?, ?)
    """, (-payload.stake, balance_after, bet_id, stamp,
          json.dumps({"total_odds": total_odds, "selections": len(payload.selections)})))
    return bet_id


def _settle_selection(conn: sqlite3.Connection, bet_id: str, selection_id: int,
                      status: str, note: str | None) -> None:
    bet = conn.execute(
        "SELECT * FROM matchiq_simulation_bets WHERE bet_id=?", (bet_id,)
    ).fetchone()
    if not bet:
        raise HTTPException(status_code=404, detail="Ticket introuvable.")
    # Après une première sélection perdante, le ticket est déjà perdu, mais
    # les autres sélections restent réglables pour conserver leurs vrais résultats.
    if bet["status"] not in {"pending", "lost"}:
        raise HTTPException(status_code=409, detail="Ce ticket est déjà réglé.")
    leg = conn.execute("""
        SELECT * FROM matchiq_simulation_selections
        WHERE selection_id=? AND bet_id=?
    """, (selection_id, bet_id)).fetchone()
    if not leg:
        raise HTTPException(status_code=404, detail="Sélection introuvable dans ce ticket.")
    if leg["status"] != "pending":
        raise HTTPException(status_code=409, detail="Cette sélection est déjà réglée.")

    stamp = _now()
    conn.execute("""
        UPDATE matchiq_simulation_selections
        SET status=?, settled_at=?, result_note=? WHERE selection_id=?
    """, (status, stamp, note, selection_id))
    legs = conn.execute(
        "SELECT * FROM matchiq_simulation_selections WHERE bet_id=? ORDER BY ordinal", (bet_id,)
    ).fetchall()
    has_loss = any(row["status"] == "lost" for row in legs)

    if has_loss:
        # Ne pas convertir les autres jambes en 'skipped': elles pourront être
        # réglées plus tard et enrichir l'analyse des marchés/sélections.
        if bet["status"] == "pending":
            conn.execute("""
                UPDATE matchiq_simulation_bets
                SET status='lost', payout=0, settled_at=? WHERE bet_id=?
            """, (stamp, bet_id))
            wallet = _wallet(conn)
            conn.execute("""
                INSERT INTO matchiq_simulation_wallet_events
                (event_type, amount, balance_after, bet_id, created_at, details_json)
                VALUES ('ticket_lost', 0, ?, ?, ?, ?)
            """, (wallet["available_balance"], bet_id, stamp,
                  json.dumps({"status": "lost", "reason": "Une sélection du combiné est perdante."})))
        else:
            conn.execute(
                "UPDATE matchiq_simulation_bets SET settled_at=? WHERE bet_id=?",
                (stamp, bet_id),
            )
        return

    if all(row["status"] in {"won", "void"} for row in legs):
        won_legs = [row for row in legs if row["status"] == "won"]
        effective_odds = math.prod(float(row["decimal_odd"]) for row in won_legs) if won_legs else 1.0
        payout = float(bet["stake"]) * effective_odds
        final_status = "won" if won_legs else "void"
        conn.execute("""
            UPDATE matchiq_simulation_bets
            SET status=?, payout=?, settled_at=? WHERE bet_id=?
        """, (final_status, payout, stamp, bet_id))
        wallet = _wallet(conn)
        new_balance = wallet["available_balance"] + payout
        conn.execute("""
            UPDATE matchiq_simulation_wallet SET available_balance=?, updated_at=? WHERE id=1
        """, (new_balance, stamp))
        conn.execute("""
            INSERT INTO matchiq_simulation_wallet_events
            (event_type, amount, balance_after, bet_id, created_at, details_json)
            VALUES ('ticket_settlement', ?, ?, ?, ?, ?)
        """, (payout, new_balance, bet_id, stamp,
              json.dumps({"status": final_status, "payout": payout})))


def _normalize_odds_label(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value or "").casefold())
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", raw)


def _manual_1x2_outcome(market: Any, selection: Any, home: Any, away: Any) -> str | None:
    market_key = _normalize_odds_label(market)
    if market_key not in {
        "1n2", "1x2", "resultatdumatch", "resultat", "matchresult",
        "matchwinner", "vainqueurdumatch", "issuefinale",
    }:
        return None
    key = _normalize_odds_label(selection)
    home_key, away_key = _normalize_odds_label(home), _normalize_odds_label(away)
    if key in {"1", "home", "homewin", "domicile", "victoiredomicile"} or (home_key and key == home_key):
        return "home_win"
    if key in {"n", "x", "draw", "nul", "matchnul", "drawnmatch"}:
        return "draw"
    if key in {"2", "away", "awaywin", "exterieur", "victoireexterieur"} or (away_key and key == away_key):
        return "away_win"
    return None


def _parse_local_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _manual_odds_comparisons(
    conn: sqlite3.Connection,
    rows: list[dict[str, Any]],
    prediction_builder=None,
) -> list[dict[str, Any]]:
    """Exploratory manual Winamax vs local 1N2 probabilities; never authorizes a bet."""
    matches: dict[str, dict[str, Any]] = {}
    try:
        matches = {
            str(row["id"]): dict(row)
            for row in conn.execute("SELECT * FROM matches").fetchall()
        }
    except sqlite3.Error:
        matches = {}
    try:
        history = [dict(row) for row in conn.execute(
            "SELECT * FROM historical_matches WHERE home_score IS NOT NULL AND away_score IS NOT NULL"
        ).fetchall()]
    except sqlite3.Error:
        history = []

    if prediction_builder is None:
        try:
            from backend.app.prediction_engine import build_pre_match_prediction as prediction_builder
        except Exception:
            prediction_builder = None

    prediction_cache: dict[str, tuple[dict[str, Any] | None, str | None]] = {}
    output: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        match_id = str(item.get("match_id") or "")
        match = matches.get(match_id)
        base = {
            "capture_id": item.get("id"), "match_id": item.get("match_id"),
            "match_title": item.get("match_title"), "competition": item.get("competition"),
            "bookmaker": item.get("bookmaker") or "Winamax", "market": item.get("market"),
            "selection": item.get("selection"), "line": item.get("line"),
            "decimal_odd": item.get("decimal_odd"), "captured_at": item.get("captured_at"),
            "source": "manual", "value_bet_permitted": False,
            "model_calibrated": False,
        }
        if match is None:
            output.append({**base, "comparison_status": "match_not_linked",
                           "explanation": "Aucun identifiant de match local fiable : cote conservée, comparaison de probabilité indisponible.",
                           "model_probability": None, "implied_probability_percent": round(100 / float(item["decimal_odd"]), 2) if float(item.get("decimal_odd") or 0) > 0 else None,
                           "exploratory_expected_return_percent": None})
            continue

        kickoff_dt = _parse_local_datetime(match.get("kickoff"))
        captured_dt = _parse_local_datetime(item.get("captured_at"))
        if kickoff_dt is not None and captured_dt is not None and captured_dt >= kickoff_dt:
            output.append({**base, "comparison_status": "capture_after_kickoff",
                           "explanation": "Capture Winamax enregistrée au coup d'envoi ou après : la probabilité pré-match n'est pas utilisée pour comparer une cote potentiellement live.",
                           "model_probability": None,
                           "implied_probability_percent": round(100 / float(item["decimal_odd"]), 2),
                           "exploratory_expected_return_percent": None})
            continue
        if kickoff_dt is None or captured_dt is None:
            output.append({**base, "comparison_status": "timestamp_unavailable",
                           "explanation": "L'horodatage de capture ou du coup d'envoi manque : aucune comparaison pré-match n'est calculée.",
                           "model_probability": None,
                           "implied_probability_percent": round(100 / float(item["decimal_odd"]), 2),
                           "exploratory_expected_return_percent": None})
            continue

        outcome = _manual_1x2_outcome(item.get("market"), item.get("selection"),
                                     match.get("home_team"), match.get("away_team"))
        if outcome is None:
            output.append({**base, "comparison_status": "market_not_comparable",
                           "explanation": "Le modèle MatchIQ ne fournit pas actuellement de probabilité validée pour ce marché. La cote est conservée sans comparaison artificielle.",
                           "model_probability": None,
                           "implied_probability_percent": round(100 / float(item["decimal_odd"]), 2),
                           "exploratory_expected_return_percent": None})
            continue

        match_key = str(match.get("id") or match_id)
        if match_key not in prediction_cache:
            if prediction_builder is None:
                prediction_cache[match_key] = (None, "Moteur de prédiction local indisponible.")
            else:
                target = _parse_local_datetime(match.get("kickoff"))
                relevant_history = []
                for hist in history:
                    hist_dt = _parse_local_datetime(hist.get("kickoff"))
                    if target is not None and hist_dt is not None and hist_dt < target:
                        relevant_history.append(hist)
                try:
                    prediction_cache[match_key] = (prediction_builder(match, relevant_history), None)
                except Exception as exc:
                    prediction_cache[match_key] = (None, type(exc).__name__)
        prediction, error = prediction_cache[match_key]
        probabilities = prediction.get("market_probabilities") if isinstance(prediction, dict) else None
        probability = probabilities.get(outcome) if isinstance(probabilities, dict) else None
        try:
            probability = float(probability) if probability is not None else None
            if probability is not None and not 0 <= probability <= 1:
                probability = None
        except (TypeError, ValueError, OverflowError):
            probability = None
        odd = float(item["decimal_odd"])
        implied = 100.0 / odd
        if probability is None:
            output.append({**base, "comparison_status": "model_probability_unavailable",
                           "explanation": error or "Aucune probabilité 1N2 exploitable n'est disponible pour ce match.",
                           "model_probability": None, "implied_probability_percent": round(implied, 2),
                           "exploratory_expected_return_percent": None})
        else:
            output.append({**base, "comparison_status": "exploratory_1x2",
                           "outcome_key": outcome,
                           "model_probability": round(probability, 6),
                           "model_probability_percent": round(probability * 100, 2),
                           "implied_probability_percent": round(implied, 2),
                           "exploratory_expected_return_percent": round((probability * odd - 1) * 100, 2),
                           "explanation": "Comparaison exploratoire entre une probabilité du modèle local non calibré et une cote Winamax saisie manuellement. Ce calcul n'est pas une value bet autorisée.",
                           "value_bet_permitted": False})
    return output


def build_manual_odds_comparisons(db_path: Path, limit: int = 300) -> list[dict[str, Any]]:
    """Read-only comparison from local SQLite. Does not call any sports provider."""
    path = Path(db_path)
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='matchiq_manual_odds'").fetchone()
            if not exists:
                return []
            safe_limit = max(1, min(int(limit), 1000))
            rows = [dict(row) for row in conn.execute(
                "SELECT * FROM matchiq_manual_odds ORDER BY captured_at DESC, id DESC LIMIT ?", (safe_limit,)
            ).fetchall()]
            return _manual_odds_comparisons(conn, rows)
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return []


def get_manual_odds_for_match(db_path: Path, match_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """Return user-entered Winamax captures for a match without external calls."""
    path = Path(db_path)
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='matchiq_manual_odds'").fetchone()
            if not exists:
                return []
            rows = conn.execute(
                "SELECT * FROM matchiq_manual_odds WHERE match_id=? ORDER BY captured_at DESC, id DESC LIMIT ?",
                (str(match_id), max(1, min(int(limit), 200))),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return []


def _update_manual_odds(conn: sqlite3.Connection, capture_id: int, body: ManualOddsUpdateInput) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM matchiq_manual_odds WHERE id=?", (capture_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Capture de cote introuvable.")
    stamp = _now()
    new_note = body.note if body.note is not None else row["note"]
    conn.execute("""
        INSERT INTO matchiq_manual_odds_revisions
        (odds_id, old_decimal_odd, new_decimal_odd, old_note, new_note, reason, changed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (capture_id, float(row["decimal_odd"]), body.decimal_odd,
          row["note"], new_note, body.reason, stamp))
    conn.execute("UPDATE matchiq_manual_odds SET decimal_odd=?, note=? WHERE id=?",
                 (body.decimal_odd, new_note, capture_id))
    updated = conn.execute("SELECT * FROM matchiq_manual_odds WHERE id=?", (capture_id,)).fetchone()
    return dict(updated)


@router.post("/api/simulation/import-legacy")
def import_legacy(request: Request, body: LegacyImportInput):
    with _db(request) as conn:
        result = import_legacy_data(conn, body.bankroll, body.bets)
        result["wallet"] = _wallet(conn)
        return result


@router.get("/api/simulation/state")
def simulation_state(request: Request, limit: int = 500):
    with _db(request) as conn:
        return {"wallet": _wallet(conn), "bets": _serialize_bets(conn, limit)}


@router.get("/api/simulation/analytics")
def simulation_analytics(request: Request):
    with _db(request) as conn:
        return _analytics(conn)


def _save_manual_odds(conn: sqlite3.Connection, body: ManualOddsInput) -> dict[str, Any]:
    stamp = _now()
    cur = conn.execute("""
        INSERT INTO matchiq_manual_odds
        (match_id, match_title, competition, home_team, away_team, kickoff,
         bookmaker, market, selection, line, decimal_odd, captured_at, note, source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual')
    """, (
        body.match_id, body.match_title, body.competition, body.home_team,
        body.away_team, body.kickoff, body.bookmaker, body.market,
        body.selection, body.line, body.decimal_odd, stamp, body.note,
    ))
    return {
        "id": int(cur.lastrowid), "match_id": body.match_id,
        "match_title": body.match_title, "competition": body.competition,
        "kickoff": body.kickoff, "bookmaker": body.bookmaker,
        "market": body.market, "selection": body.selection,
        "line": body.line, "decimal_odd": body.decimal_odd,
        "captured_at": stamp, "source": "manual",
    }


@router.post("/api/simulation/odds")
def save_manual_odds(request: Request, body: ManualOddsInput):
    with _db(request) as conn:
        return _save_manual_odds(conn, body)


@router.get("/api/simulation/odds")
def list_manual_odds(request: Request, match_id: str | None = None, limit: int = 100):
    with _db(request) as conn:
        safe_limit = max(1, min(int(limit), 500))
        if match_id:
            rows = conn.execute("""
                SELECT * FROM matchiq_manual_odds WHERE match_id=?
                ORDER BY captured_at DESC LIMIT ?
            """, (match_id, safe_limit)).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM matchiq_manual_odds
                ORDER BY captured_at DESC LIMIT ?
            """, (safe_limit,)).fetchall()
        return {"items": [dict(row) for row in rows]}


@router.put("/api/simulation/odds/{capture_id}")
def update_manual_odds(request: Request, capture_id: int, body: ManualOddsUpdateInput):
    with _db(request) as conn:
        return _update_manual_odds(conn, capture_id, body)


@router.get("/api/simulation/odds/analysis")
def manual_odds_analysis(request: Request, limit: int = 300):
    with _db(request) as conn:
        safe_limit = max(1, min(int(limit), 1000))
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM matchiq_manual_odds ORDER BY captured_at DESC, id DESC LIMIT ?", (safe_limit,)
        ).fetchall()]
        return {
            "items": _manual_odds_comparisons(conn, rows),
            "value_bet_permitted": False,
            "note": "Les cotes Winamax manuelles sont comparées séparément. Le modèle actuel n'est pas calibré et aucun statut de value bet n'est autorisé.",
        }


@router.post("/api/simulation/bets")
def place_simulated_bet(request: Request, body: PlaceBetInput):
    with _db(request) as conn:
        bet_id = _create_bet(conn, body)
        return {
            "bet_id": bet_id, "wallet": _wallet(conn),
            "bets": _serialize_bets(conn, 500), "analytics": _analytics(conn),
            "note": "Ticket virtuel enregistré. Aucun pari réel ni appel fournisseur effectué.",
        }


@router.post("/api/simulation/bets/{bet_id}/selections/{selection_id}/settle")
def settle_simulated_selection(
    request: Request, bet_id: str, selection_id: int, body: SettleSelectionInput
):
    with _db(request) as conn:
        _settle_selection(conn, bet_id, selection_id, body.status, body.note)
        return {
            "wallet": _wallet(conn), "bets": _serialize_bets(conn, 500),
            "analytics": _analytics(conn),
        }


def _deterministic_analysis(metrics: dict[str, Any]) -> str:
    if not metrics["total_bets"]:
        return "Aucun ticket n'est encore enregistré. Saisis une cote Winamax, crée un ticket virtuel et règle chaque sélection après le match pour commencer l'analyse."
    lines = [
        "BILAN FACTUEL DE TES PARIS SIMULÉS",
        f"Tickets : {metrics['total_bets']} · réglés : {metrics['settled_bets']} · en attente : {metrics['pending_bets']}.",
        f"Gagnés : {metrics['won_bets']} · perdus : {metrics['lost_bets']} · remboursés : {metrics['void_bets']}.",
        f"Mises réglées : {metrics['total_staked_settled']:.2f} € · retours : {metrics['total_returned']:.2f} € · résultat net : {metrics['profit']:+.2f} €.",
    ]
    if metrics["roi_percent"] is not None:
        lines.append(f"ROI observé sur les tickets réglés : {metrics['roi_percent']:+.2f} %.")
    if metrics["win_rate_percent"] is not None:
        lines.append(f"Taux de tickets gagnants parmi les tickets gagnés/perdus : {metrics['win_rate_percent']:.1f} %.")
    if metrics["selection_results_by_market"]:
        lines.append("Résultats connus par marché :")
        for market, values in metrics["selection_results_by_market"].items():
            lines.append(f"- {market} : {values['won']} gagnée(s), {values['lost']} perdue(s), {values['void']} annulée(s).")
    lines.append("Ces chiffres décrivent les résultats observés ; ils ne prouvent pas à eux seuls que les décisions étaient bonnes ou mauvaises. Il faut comparer la cote, l'estimation disponible au moment du pari et les faits du match.")
    return "\n".join(lines)


@router.post("/api/simulation/analysis")
def analyze_simulation_history(request: Request):
    with _db(request) as conn:
        metrics = _analytics(conn)
        bets = _serialize_bets(conn, 40)
        manual_captures = [dict(row) for row in conn.execute(
            "SELECT id, match_id, match_title, market, selection, line, decimal_odd, captured_at, note "
            "FROM matchiq_manual_odds WHERE bookmaker='Winamax' ORDER BY captured_at DESC, id DESC LIMIT 100"
        ).fetchall()]
        # Enrichir avec les scores déjà présents dans SQLite uniquement (aucun appel externe).
        for bet in bets:
            for selection in bet["selections"]:
                mid = selection.get("matchId")
                if not mid:
                    continue
                for table in ("matches", "historical_matches"):
                    try:
                        score = conn.execute(
                            f"SELECT home_score, away_score FROM {table} WHERE id=?", (mid,)
                        ).fetchone()
                    except sqlite3.Error:
                        score = None
                    if score and score["home_score"] is not None and score["away_score"] is not None:
                        selection["recorded_score"] = f"{score['home_score']}-{score['away_score']}"
                        break
    facts = _deterministic_analysis(metrics)
    if not bets:
        return {"mode": "statistical_fallback", "model": None, "analysis": facts,
                "metrics": metrics, "note": "Analyse locale sans appel API externe."}
    prompt = {
        "metrics": metrics,
        "recent_tickets": bets,
        "recent_manual_winamax_odds": manual_captures,
    }
    system = (
        "Tu es l'analyste de performance de MatchIQ. Analyse uniquement les paris simulés fournis. "
        "Distingue faits observés, hypothèses et informations absentes. Pour chaque perte, identifie la sélection perdante si son résultat est connu; "
        "n'invente jamais une composition, blessure, statistique, cote de clôture ou cause tactique. "
        "Un pari perdu n'est pas automatiquement une mauvaise décision et un pari gagné n'est pas automatiquement une bonne décision. "
        "Évalue la discipline de mise, les combinés, les marchés récurrents et les cotes seulement si les données sont présentes. "
        "Les cotes Winamax fournies sont des captures saisies manuellement par l'utilisateur: conserve leur provenance, leur horodatage et leur marché; ne les présente jamais comme une cote API. "
        "Ne qualifie jamais une cote manuelle de value bet confirmée; les comparaisons du modèle sont exploratoires tant que la calibration n'est pas validée. "
        "Distingue une jambe perdante des autres jambes effectivement gagnantes/perdantes, même lorsque le combiné a déjà été perdu. "
        "Donne 3 à 5 améliorations concrètes et mesurables, sans promettre de gains. Réponds en français, clairement et avec des sections courtes."
    )
    try:
        response = httpx.post(
            f"{OLLAMA_BASE_URL}/api/chat",
            json={"model": OLLAMA_MODEL, "stream": False,
                  "messages": [{"role": "system", "content": system},
                               {"role": "user", "content": json.dumps(prompt, ensure_ascii=False, default=str)}],
                  "options": {"temperature": 0.2}},
            timeout=90.0,
        )
        response.raise_for_status()
        data = response.json()
        answer = ((data.get("message") or {}).get("content") or "").strip()
        if not answer:
            raise RuntimeError("Ollama a renvoyé une réponse vide.")
        return {"mode": "ollama_local", "model": OLLAMA_MODEL,
                "analysis": answer, "metrics": metrics,
                "note": "Analyse générée par Ollama local. Elle n'utilise aucun quota de fournisseur sportif."}
    except (httpx.HTTPError, ValueError, RuntimeError, AttributeError, TypeError) as exc:
        return {"mode": "statistical_fallback", "model": None,
                "analysis": facts + "\n\nAnalyse IA locale indisponible pour le moment. Les données statistiques ci-dessus restent consultables.",
                "metrics": metrics,
                "note": f"Ollama local indisponible ({type(exc).__name__}). Aucun appel API sportif effectué."}
