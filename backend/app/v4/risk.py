"""Gestion de mise et de risque, sans exécuter de pari.

Le module ne connaît ni bookmaker ni compte : il transforme une probabilité et
une cote en une proposition de mise plafonnée. La décision finale reste humaine
et aucune mise n'est envoyée à un opérateur.

Conventions financières (une seule source de vérité) :

- ``kelly_full`` est la fraction théorique de bankroll f* = (p·o − 1) / (o − 1) ;
- ``kelly_fraction`` (0,25) est la **part de Kelly appliquée**, jamais une part
  de bankroll : la mise théorique vaut 0,25 × f* × bankroll ;
- ``max_stake_fraction`` (0,02) est un plafond dur **par sélection**, indépendant
  de Kelly ;
- ``max_portfolio_exposure_fraction`` (0,10) plafonne la somme des mises encore
  risquées sur le portefeuille ;
- ``max_match_exposure_fraction`` (0,02) plafonne l'exposition sur une même
  rencontre, parce que deux sélections d'un même match sont corrélées.

Aucune de ces limites ne peut être contournée par un appel direct : le champ
``recommendation_allowed`` n'est vrai que si la décision du moteur est
``value_candidate``, que la cote est fraîche et que la valeur est éligible.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

MAX_SINGLE_RISK = 0.02
MAX_TOTAL_RISK = 0.10
MAX_MATCH_RISK = 0.02
MAX_DRAWDOWN_ALERT = 0.20
KELLY_FRACTION = 0.25
MIN_EDGE_PERCENT = 3.0


@dataclass(frozen=True)
class RiskPolicy:
    """Paramètres explicites du moteur de risque (valeurs validées MatchIQ)."""

    kelly_fraction: float = KELLY_FRACTION
    max_stake_fraction: float = MAX_SINGLE_RISK
    max_portfolio_exposure_fraction: float = MAX_TOTAL_RISK
    max_match_exposure_fraction: float = MAX_MATCH_RISK
    min_edge_percent: float = MIN_EDGE_PERCENT
    require_value_eligible: bool = True
    require_fresh_odds: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "kelly_fraction": self.kelly_fraction,
            "max_stake_fraction": self.max_stake_fraction,
            "max_portfolio_exposure_fraction": self.max_portfolio_exposure_fraction,
            "max_match_exposure_fraction": self.max_match_exposure_fraction,
            "min_edge_percent": self.min_edge_percent,
            "require_value_eligible": self.require_value_eligible,
            "require_fresh_odds": self.require_fresh_odds,
            "definitions": {
                "kelly_fraction": "part de Kelly complet appliquée (0,25 = 25 % de la mise théorique)",
                "max_stake_fraction": "plafond dur de mise par sélection, en fraction de bankroll",
                "max_portfolio_exposure_fraction": "plafond de la somme des mises risquées du portefeuille",
                "max_match_exposure_fraction": "plafond d'exposition sur une seule rencontre",
            },
            "execution": "manual_only",
        }


DEFAULT_POLICY = RiskPolicy()


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def kelly_fraction(probability: float, odd: float) -> float:
    """Fraction de Kelly complète, jamais négative.

    f* = (p·o − 1) / (o − 1). C'est une fraction de bankroll théorique ; elle
    n'est jamais publiée telle quelle comme mise.
    """
    p = _finite(probability)
    o = _finite(odd)
    if not 0.0 < p < 1.0 or o <= 1.0:
        return 0.0
    value = (p * o - 1.0) / (o - 1.0)
    return max(0.0, value)


def _floor_cents(amount: float) -> float:
    """Arrondit vers le bas au centime : un plafond ne peut jamais être dépassé."""
    if not math.isfinite(amount) or amount <= 0:
        return 0.0
    return math.floor(amount * 100.0 + 1e-9) / 100.0


def propose_stake(
    probability: float,
    odd: float,
    bankroll: float,
    *,
    fraction: float | None = None,
    max_risk: float | None = None,
    min_edge: float | None = None,
    policy: RiskPolicy | None = None,
    decision: str | None = None,
    odds_state: str = "fresh",
    value_eligible: bool | None = None,
    match_exposure: float = 0.0,
    portfolio_exposure: float = 0.0,
) -> dict[str, Any]:
    """Mise fractionnaire plafonnée, avec toutes les raisons de refus.

    ``decision`` reflète la sortie du moteur (`value_candidate`, `no_value`,
    `no_odds`, `avoid`, `value_unconfirmed`). Il est optionnel pour l'usage
    « calculateur » historique, mais renseigné il conditionne
    ``recommendation_allowed`` : aucune autre valeur que `value_candidate` ne
    peut produire une recommandation de mise.
    """
    settings = policy or DEFAULT_POLICY
    fraction_used = settings.kelly_fraction if fraction is None else _finite(fraction)
    cap = settings.max_stake_fraction if max_risk is None else _finite(max_risk)
    edge_floor = settings.min_edge_percent if min_edge is None else _finite(min_edge)
    eligible = settings.require_value_eligible if value_eligible is None else bool(value_eligible)

    p = _finite(probability)
    o = _finite(odd)
    bank = _finite(bankroll)
    match_used = max(0.0, _finite(match_exposure))
    portfolio_used = max(0.0, _finite(portfolio_exposure))

    edge = p * o - 1.0 if o > 1 else -1.0
    full = kelly_fraction(p, o)
    reasons: list[str] = []
    if bank <= 0:
        reasons.append("bankroll_invalide")
    if not 0.0 < p < 1.0:
        reasons.append("probabilite_invalide")
    if o <= 1.0:
        reasons.append("cote_invalide")
    if edge * 100.0 <= edge_floor:
        reasons.append("esperance_insuffisante")
    if full <= 0:
        reasons.append("kelly_nul")

    target = min(cap, full * max(0.0, fraction_used)) * bank
    match_room = max(0.0, settings.max_match_exposure_fraction * bank - match_used)
    portfolio_room = max(0.0, settings.max_portfolio_exposure_fraction * bank - portfolio_used)
    if bank > 0:
        if match_room <= 0:
            reasons.append("exposition_match_saturee")
        if portfolio_room <= 0:
            reasons.append("exposition_portefeuille_saturee")

    stake = _floor_cents(min(target, match_room, portfolio_room, bank))
    limited_by = None
    if target > 0 and stake + 1e-9 < target:
        if match_room <= portfolio_room and match_room < target:
            limited_by = "exposition_match"
        elif portfolio_room < target:
            limited_by = "exposition_portefeuille"
        elif bank < target:
            limited_by = "bankroll"
    if reasons:
        stake = 0.0

    gating: list[str] = []
    if decision is not None:
        if decision != "value_candidate":
            gating.append(f"decision_non_eligible:{decision}")
    if settings.require_fresh_odds and odds_state != "fresh":
        gating.append(f"cote_{odds_state}")
    if settings.require_value_eligible and not eligible:
        gating.append("valeur_non_eligible")
    recommendation_allowed = (not reasons) and stake > 0 and not gating

    return {
        "policy": settings.as_dict(),
        "probability": round(p, 6),
        "odd": round(o, 3),
        "edge_percent": round(edge * 100, 3),
        "kelly_full_percent": round(full * 100, 3),
        "kelly_fraction_used": round(fraction_used, 3),
        "kelly_applied_percent": round(full * fraction_used * 100, 3),
        "risk_percent": round((stake / bank) * 100, 4) if bank > 0 else 0.0,
        "stake": stake,
        "max_risk_percent": round(cap * 100, 3),
        "remaining_match_capacity": round(match_room, 2) if bank > 0 else 0.0,
        "remaining_portfolio_capacity": round(portfolio_room, 2) if bank > 0 else 0.0,
        "limited_by": limited_by,
        "allowed": not reasons,
        "reasons": reasons,
        "decision": decision,
        "odds_state": odds_state,
        "value_eligible": eligible,
        "gating_reasons": gating,
        "recommendation_allowed": recommendation_allowed,
        "execution": "manual_only",
    }


def portfolio_risk(
    stakes: Iterable[Any],
    bankroll: float,
    *,
    max_total: float | None = None,
    max_match: float | None = None,
    policy: RiskPolicy | None = None,
) -> dict[str, Any]:
    """Contrôle l'exposition cumulée ; ne modifie jamais les mises.

    Les éléments peuvent être des montants ou des dictionnaires portant
    ``stake`` et, s'ils sont connus, ``match_id`` / ``competition``. Aucune
    matrice de corrélation n'est inventée : les sélections d'une même
    rencontre sont simplement plafonnées ensemble, et les autres sont
    signalées comme potentiellement corrélées par marché.
    """
    settings = policy or DEFAULT_POLICY
    total_cap = settings.max_portfolio_exposure_fraction if max_total is None else _finite(max_total)
    match_cap = settings.max_match_exposure_fraction if max_match is None else _finite(max_match)
    bank = _finite(bankroll)

    amounts: list[float] = []
    by_match: dict[str, float] = {}
    by_competition: dict[str, float] = {}
    uncorrelated_unknown = 0
    for item in stakes:
        if isinstance(item, dict):
            amount = _finite(item.get("stake", 0))
            match_key = str(item.get("match_id") or "").strip()
            competition = str(item.get("competition") or "").strip()
        else:
            amount = _finite(item)
            match_key, competition = "", ""
        if amount <= 0:
            continue
        amounts.append(amount)
        if match_key:
            by_match[match_key] = by_match.get(match_key, 0.0) + amount
        else:
            uncorrelated_unknown += 1
        if competition:
            by_competition[competition] = by_competition.get(competition, 0.0) + amount

    total = sum(amounts)
    ratio = total / bank if bank > 0 else 1.0
    violations: list[str] = []
    if bank <= 0:
        violations.append("bankroll_invalide")
    if ratio > total_cap + 1e-12:
        violations.append("exposition_totale_depassee")
    saturated = {
        key: round(value, 2)
        for key, value in by_match.items()
        if bank > 0 and value > match_cap * bank + 1e-9
    }
    if saturated:
        violations.append("exposition_match_depassee")
    correlated_matches = {key: round(value, 2) for key, value in by_match.items() if value > 0}

    return {
        "policy": settings.as_dict(),
        "bankroll": round(bank, 2),
        "stake_count": len(amounts),
        "total_stake": round(total, 2),
        "total_risk_percent": round(ratio * 100, 3),
        "max_total_percent": round(total_cap * 100, 3),
        "max_match_percent": round(match_cap * 100, 3),
        "exposure_by_match": correlated_matches,
        "exposure_by_competition": {
            key: round(value, 2) for key, value in by_competition.items()
        },
        "stakes_without_match_id": uncorrelated_unknown,
        "correlation_note": (
            "Deux sélections d'un même match (1X2, Over 2.5, BTTS) sont corrélées : "
            "leur somme est plafonnée ensemble. Aucun coefficient de corrélation "
            "n'est estimé faute de données ; le plafond reste conservateur."
        ),
        "violations": violations,
        "allowed": not violations,
        "reason": violations[0] if violations else None,
        "execution": "manual_only",
    }


def drawdown(equity_curve: Iterable[float]) -> dict[str, Any]:
    """Calcule le drawdown maximal d'une courbe de capital."""
    peak = None
    worst = 0.0
    for raw in equity_curve:
        value = _finite(raw)
        if peak is None or value > peak:
            peak = value
        if peak and peak > 0:
            worst = max(worst, (peak - value) / peak)
    return {
        "max_drawdown_percent": round(worst * 100, 3),
        "alert": worst >= MAX_DRAWDOWN_ALERT,
        "threshold_percent": round(MAX_DRAWDOWN_ALERT * 100, 3),
    }
