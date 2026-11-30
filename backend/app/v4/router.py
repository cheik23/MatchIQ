"""Routes MatchIQ 4.0 : mesure, fraîcheur et lecture du contexte versionné."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from backend.app.v4 import health as health_module
from backend.app.v4.model_performance import summarize as summarize_models
from backend.app.v4.odds_movement import clv_for_selection, movement_for_match
from backend.app.v4.risk import drawdown, portfolio_risk, propose_stake

router = APIRouter(prefix="/api/v4", tags=["MatchIQ 4.0"])


def _connect(request: Request) -> sqlite3.Connection:
    path = getattr(request.app.state, "db_path", None)
    if path is None:
        raise HTTPException(status_code=500, detail="Chemin SQLite indisponible.")
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


@router.get("/health")
def data_health(request: Request):
    conn = _connect(request)
    try:
        return health_module.audit(conn)
    finally:
        conn.close()


@router.get("/model/performance")
def model_performance(
    request: Request,
    source: str = Query(default="backtest", pattern="^(backtest|live|all)$"),
    market: str | None = Query(default=None, max_length=80),
):
    conn = _connect(request)
    try:
        flag = None if source == "all" else (1 if source == "backtest" else 0)
        return summarize_models(conn, is_backtest=flag, market=market)
    finally:
        conn.close()


@router.get("/odds/movement/{match_id}")
def odds_movement(
    request: Request,
    match_id: str,
    market: str | None = Query(default=None, max_length=80),
):
    conn = _connect(request)
    try:
        return movement_for_match(conn, match_id, market=market)
    finally:
        conn.close()


@router.get("/odds/clv")
def odds_clv(
    request: Request,
    match_id: str = Query(..., min_length=1),
    selection: str = Query(..., min_length=1),
    taken_odd: float = Query(..., gt=1.0),
    market: str = Query(default="1x2", max_length=80),
):
    conn = _connect(request)
    try:
        return clv_for_selection(conn, match_id, selection, taken_odd, market=market)
    finally:
        conn.close()


@router.get("/risk/stake")
def risk_stake(
    probability: float = Query(..., gt=0.0, lt=1.0),
    odd: float = Query(..., gt=1.0),
    bankroll: float = Query(..., gt=0.0),
    fraction: float = Query(default=0.25, gt=0.0, le=1.0),
    max_risk: float = Query(default=0.02, gt=0.0, le=0.1),
    decision: str = Query(
        default="unspecified",
        max_length=40,
        description="Verdict du moteur : seule la valeur `value_candidate` autorise une recommandation.",
    ),
    odds_state: str = Query(default="missing", max_length=20),
    value_eligible: bool = Query(default=False),
    match_exposure: float = Query(default=0.0, ge=0.0),
    portfolio_exposure: float = Query(default=0.0, ge=0.0),
):
    """Calculateur de mise, jamais contournement du moteur de décision.

    Le calcul Kelly reste visible, mais `recommendation_allowed` n'est vrai que
    si le verdict transmis est `value_candidate`, que la cote est fraîche et
    que la valeur est éligible. Par défaut (aucun verdict), aucune
    recommandation n'est publiée.
    """
    return propose_stake(
        probability, odd, bankroll, fraction=fraction, max_risk=max_risk,
        decision=decision, odds_state=odds_state, value_eligible=value_eligible,
        match_exposure=match_exposure, portfolio_exposure=portfolio_exposure,
    )


@router.post("/risk/portfolio")
def risk_portfolio(payload: dict[str, Any]):
    """Contrôle agrégé par rencontre et par portefeuille ; aucune mise exécutée."""
    try:
        stakes = payload.get("stakes") or []
        bankroll = float(payload.get("bankroll") or 0)
        max_total = payload.get("max_total")
        max_match = payload.get("max_match")
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Portefeuille invalide.") from exc
    return portfolio_risk(
        stakes, bankroll,
        max_total=None if max_total is None else float(max_total),
        max_match=None if max_match is None else float(max_match),
    )


@router.get("/risk/drawdown")
def risk_drawdown(
    equity: str = Query(..., description="Courbe de capital séparée par des virgules"),
):
    try:
        values = [float(item) for item in equity.split(",") if item.strip()]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Courbe de capital invalide.") from exc
    return drawdown(values)


@router.get("/matches/{match_id}/analysis-history")
def analysis_history(
    request: Request,
    match_id: str,
    limit: int = Query(default=20, ge=1, le=100),
):
    conn = _connect(request)
    try:
        rows = conn.execute(
            "SELECT version_id, as_of, inputs_hash, model_version, created_at, "
            "coverage_json FROM match_analysis_context_versions "
            "WHERE match_id=? ORDER BY version_id DESC LIMIT ?",
            (match_id, limit),
        ).fetchall()
        return {
            "match_id": match_id,
            "versions": [
                {
                    "version_id": row["version_id"],
                    "as_of": row["as_of"],
                    "inputs_hash": row["inputs_hash"],
                    "model_version": row["model_version"],
                    "created_at": row["created_at"],
                    "coverage": json.loads(row["coverage_json"] or "{}"),
                }
                for row in rows
            ],
            "count": len(rows),
            "note": "Chaque hash différent représente un changement de fond, pas un simple rafraîchissement.",
        }
    finally:
        conn.close()


@router.get("/matches/{match_id}/player-impact")
def player_impact(request: Request, match_id: str):
    """Impact descriptif du XI probable, sans attribuer de causalité aux joueurs."""
    conn = _connect(request)
    try:
        row = conn.execute(
            "SELECT version_id, as_of, payload FROM match_analysis_context_versions "
            "WHERE match_id=? ORDER BY version_id DESC LIMIT 1",
            (match_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Aucun contexte versionné pour ce match.")
        payload = json.loads(row["payload"] or "{}")
        xi = ((payload.get("fusion") or {}).get("xi") or {})
        changes = {
            side: (xi.get(side) or {}).get("changes") or []
            for side in ("home", "away")
        }
        return {
            "match_id": match_id,
            "version_id": row["version_id"],
            "as_of": row["as_of"],
            "mode": payload.get("mode"),
            "fusion_active": (payload.get("fusion") or {}).get("active"),
            "changes": changes,
            "change_count": {side: len(items) for side, items in changes.items()},
            "availability": payload.get("availability") or {},
            "interpretation": (
                "Description d'un écart entre XI probable et XI de référence ; "
                "aucun effet causal individuel n'est prouvé par ce seul écart."
            ),
        }
    finally:
        conn.close()


@router.get("/players/rankings")
def player_rankings(
    request: Request,
    position: str | None = Query(default=None, max_length=40),
    min_minutes: int = Query(default=450, ge=0, le=10000),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Classement mesuré, avec minutes et fiabilité visibles.

    Le classement n'utilise pas de note éditoriale : il expose le taux de
    contribution du modèle et laisse l'échantillon à côté du rang.
    """
    conn = _connect(request)
    try:
        clause = " AND r.position_group=?" if position else ""
        params: list[Any] = [min_minutes]
        if position:
            params.append(position)
        params.append(limit)
        rows = conn.execute(
            "SELECT p.display_name, r.player_key, r.team_id, r.position_group, "
            "r.matches_used, r.minutes, r.attack_rate, r.defence_rate, "
            "r.overall_rate, r.reliability, r.uncertainty, r.as_of "
            "FROM player_ratings r JOIN players p ON p.player_key=r.player_key "
            "WHERE r.minutes >= ? AND r.computed_at = ("
            "  SELECT MAX(r2.computed_at) FROM player_ratings r2 "
            "  WHERE r2.player_key=r.player_key)" + clause +
            " ORDER BY r.overall_rate DESC, r.minutes DESC LIMIT ?",
            params,
        ).fetchall()
        items = []
        for index, row in enumerate(rows, start=1):
            item = dict(row)
            item["rank"] = index
            item["sample_warning"] = item["minutes"] < 900
            items.append(item)
        return {
            "items": items,
            "count": len(items),
            "filters": {"position": position, "min_minutes": min_minutes},
            "note": (
                "Classement descriptif sur les ratings persistés. Les minutes et la "
                "fiabilité sont affichées ; aucun joueur n'est noté manuellement."
            ),
        }
    finally:
        conn.close()