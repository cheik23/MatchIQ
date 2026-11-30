"""Production des probabilités pour un match, sans dupliquer le moteur 2.0."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.app.match_identity import parse_datetime
from backend.app.v3.temporal import filter_finished_history
from backend.app.prediction_engine import (
    InsufficientHistoryError,
    build_pre_match_prediction,
)


def predict(
    conn: sqlite3.Connection,
    match: dict[str, Any],
    *,
    history_rows: list[dict[str, Any]] | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Probabilités pré-match du moteur unifié, pour un match non commencé.

    Lève `InsufficientHistoryError` si l'historique compatible est trop mince :
    l'appelant doit alors répondre « données insuffisantes », jamais une
    probabilité inventée.
    """
    kickoff = match.get("kickoff")
    if not kickoff:
        raise InsufficientHistoryError("Date du match absente.")

    # Un score n'est disponible qu'après la fin de la rencontre. ``kickoff``
    # seul laisserait entrer une rencontre encore en jeu (fuite in-play).
    if history_rows is None:
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM historical_matches WHERE kickoff < ? ORDER BY kickoff DESC",
            (kickoff,),
        )]
        rows = filter_finished_history(rows, kickoff)
    else:
        # L'appelant peut charger l'historique une seule fois pour plusieurs
        # rencontres : chaque rencontre garde sa propre borne de fin.
        rows = filter_finished_history(history_rows, kickoff)

    # Une analyse live ne doit lire que ce qui est connu au moment où elle est
    # produite. Sans cutoff explicite, `kickoff` laisserait entrer des absences
    # publiées plus tard dans la journée.
    reference = as_of or datetime.now(timezone.utc).isoformat()
    kickoff_dt = parse_datetime(kickoff)
    reference_dt = parse_datetime(reference)
    if kickoff_dt and reference_dt and reference_dt > kickoff_dt:
        reference = kickoff

    context: dict[str, Any] | None
    try:
        from backend.app.v2.unified_context import build_context

        context = build_context(conn, match, as_of=reference).as_dict()
    except Exception as exc:  # noqa: BLE001 - dégradation explicite et tracée
        context = {"mode": "unavailable", "error": type(exc).__name__}

    prediction = build_pre_match_prediction(
        match,
        rows,
        context=context if context.get("mode") != "unavailable" else None,
    )
    prediction["unified_context"] = context
    return prediction
