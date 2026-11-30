"""Modèle de buts (L5) : Dixon-Coles, marchés dérivés, incertitude.

Un seul endroit produit la grille de scores et les libellés. Le bug historique
« Over 0,5 affiché comme Over 2,5 » venait d'un parsage de libellé côté
frontend ; ici la clé et le seuil sont produits ensemble et ne peuvent pas
diverger.
"""
from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

MAX_GOALS = 10
RHO_BOUNDS = (-0.20, 0.20)
MODEL_VERSION = "goals-dc-v2.1"

# Politique de troncature : la grille grandit jusqu'à ce que la masse hors
# grille soit négligeable devant la précision annoncée (1e-9), ou jusqu'au
# plafond de sécurité. Au-delà du plafond, la distribution est explicitement
# déclarée tronquée : elle n'est jamais présentée comme complète.
GRID_TAIL_TOLERANCE = 1e-9
MAX_GOALS_CAP = 80

# Seuils de buts pris en charge (clé -> nombre de buts nécessaires).
OVER_THRESHOLDS = {
    "over_0_5": 1,
    "over_1_5": 2,
    "over_2_5": 3,
    "over_3_5": 4,
    "over_4_5": 5,
}


def poisson(k: int, lam: float) -> float:
    if k < 0:
        return 0.0
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))


def tau(home: int, away: int, lh: float, la: float, rho: float) -> float:
    """Correction Dixon-Coles des quatre scores les plus fréquents."""
    if home == 0 and away == 0:
        return 1.0 - lh * la * rho
    if home == 0 and away == 1:
        return 1.0 + lh * rho
    if home == 1 and away == 0:
        return 1.0 + la * rho
    if home == 1 and away == 1:
        return 1.0 - rho
    return 1.0


def _clamp_lambda(value: float) -> float:
    return max(0.02, min(6.0, float(value)))


def _raw_grid(
    home_lambda: float, away_lambda: float, rho: float, max_goals: int
) -> tuple[list[tuple[int, int, float]], float]:
    home_lambda = _clamp_lambda(home_lambda)
    away_lambda = _clamp_lambda(away_lambda)
    home = [poisson(k, home_lambda) for k in range(max_goals + 1)]
    away = [poisson(k, away_lambda) for k in range(max_goals + 1)]
    grid = []
    for h in range(max_goals + 1):
        for a in range(max_goals + 1):
            probability = home[h] * away[a] * tau(h, a, home_lambda, away_lambda, rho)
            grid.append((h, a, max(0.0, probability)))
    return grid, sum(p for _, _, p in grid)


def _poisson_cdf(max_goals: int, lam: float) -> float:
    return sum(poisson(k, lam) for k in range(max_goals + 1))


def _min_goals_for_marginal_tail(lam: float, target: float, cap: int) -> int:
    """Plus petite borne m telle que P(X > m) <= target pour une marginale."""
    covered = poisson(0, lam)
    bound = 0
    while covered < 1.0 - target and bound < cap:
        bound += 1
        covered += poisson(bound, lam)
    return bound


def adaptive_grid(
    home_lambda: float,
    away_lambda: float,
    rho: float = 0.0,
    *,
    min_goals: int = MAX_GOALS,
    tolerance: float = GRID_TAIL_TOLERANCE,
    cap: int = MAX_GOALS_CAP,
) -> tuple[list[tuple[int, int, float]], dict[str, Any]]:
    """Grille dont la taille suit les λ, avec masse hors grille mesurée.

    La borne est d'abord choisie par les queues marginales (union bound : la
    masse omise du produit est au plus la somme des deux queues), puis la masse
    exacte de la grille Dixon-Coles est vérifiée et la borne augmentée si
    besoin. La renormalisation finale porte donc sur une masse
    >= 1 - tolerance.
    """
    home_lambda = _clamp_lambda(home_lambda)
    away_lambda = _clamp_lambda(away_lambda)
    target = max(tolerance, 0.0) / 4.0
    bound = max(
        int(min_goals),
        _min_goals_for_marginal_tail(home_lambda, target, cap),
        _min_goals_for_marginal_tail(away_lambda, target, cap),
    )
    bound = min(max(bound, 2), cap)
    while True:
        grid, covered = _raw_grid(home_lambda, away_lambda, rho, bound)
        tail = max(0.0, 1.0 - covered)
        if tail <= tolerance or bound >= cap:
            break
        bound = min(cap, bound + max(2, bound // 4))
    status = "complete" if tail <= tolerance else "truncated_at_cap"
    diagnostics = {
        "max_goals": bound,
        "grid_size": (bound + 1) ** 2,
        "covered_mass_before_normalisation": round(covered, 12),
        "tail_mass_before_normalisation": round(tail, 12),
        "normalisation_factor": round(1.0 / covered, 12) if covered > 0 else None,
        "tolerance": tolerance,
        "cap": cap,
        "status": status,
        "rule": (
            "tail_mass <= tolerance : distribution complète à la tolérance "
            "annoncée ; sinon truncated_at_cap et probabilités conditionnelles."
        ),
    }
    return grid, diagnostics


def score_grid(
    home_lambda: float,
    away_lambda: float,
    rho: float = 0.0,
    max_goals: int | None = None,
) -> list[tuple[int, int, float]]:
    """Grille adaptative normalisée, taille pilotée par les λ.

    ``max_goals`` n'est plus un plafond : c'est une borne minimale (compatibilité
    des appels existants). La queue est mesurée par :func:`grid_truncation` et
    reste sous ``GRID_TAIL_TOLERANCE`` sauf au plafond de sécurité.
    """
    grid, diagnostics = adaptive_grid(
        home_lambda, away_lambda, rho, min_goals=max_goals or MAX_GOALS
    )
    total = sum(p for _, _, p in grid)
    if total <= 0:
        raise ValueError("Distribution des scores vide : λ invalide.")
    return [(h, a, p / total) for h, a, p in grid]


def grid_truncation(
    home_lambda: float, away_lambda: float, rho: float = 0.0, max_goals: int = MAX_GOALS
) -> dict[str, Any]:
    """Masse hors grille avant normalisation, à la taille réellement utilisée."""
    _, diagnostics = adaptive_grid(
        home_lambda, away_lambda, rho, min_goals=max_goals
    )
    return diagnostics


def _labels() -> dict[str, str]:
    labels = {
        "home_win": "Victoire domicile",
        "draw": "Match nul",
        "away_win": "Victoire extérieure",
        "double_chance_1x": "Double chance 1N",
        "double_chance_12": "Pas de match nul (12)",
        "double_chance_x2": "Double chance N2",
        "btts_yes": "Les deux équipes marquent : oui",
        "btts_no": "Les deux équipes marquent : non",
        "home_clean_sheet": "Domicile garde sa cage inviolée",
        "away_clean_sheet": "Extérieur garde sa cage inviolée",
        "home_win_to_nil": "Victoire domicile sans encaisser",
        "away_win_to_nil": "Victoire extérieure sans encaisser",
        "home_win_by_1": "Domicile gagne par exactement 1 but",
        "home_win_by_2": "Domicile gagne par exactement 2 buts",
        "away_win_by_1": "Extérieur gagne par exactement 1 but",
        "away_win_by_2": "Extérieur gagne par exactement 2 buts",
        "home_win_by_3_plus": "Domicile gagne par 3 buts ou plus",
        "away_win_by_3_plus": "Extérieur gagne par 3 buts ou plus",
    }
    for key, goals in OVER_THRESHOLDS.items():
        threshold = goals - 0.5
        labels[key] = f"Plus de {threshold} buts"
        labels[key.replace("over_", "under_")] = f"Moins de {threshold} buts"
        for side, name in (("home", "Domicile"), ("away", "Extérieur")):
            labels[f"{side}_goals_{key}"] = f"{name} : plus de {threshold} buts"
            labels[f"{side}_goals_{key.replace('over_', 'under_')}"] = (
                f"{name} : moins de {threshold} buts"
            )
    return labels


MARKET_LABELS = _labels()


def market_probabilities(
    home_lambda: float, away_lambda: float, rho: float = 0.0
) -> tuple[dict[str, float], dict[str, str], list[tuple[int, int, float]]]:
    grid = score_grid(home_lambda, away_lambda, rho)

    def chance(predicate) -> float:
        return sum(p for h, a, p in grid if predicate(h, a))

    probs: dict[str, float] = {
        "home_win": chance(lambda h, a: h > a),
        "draw": chance(lambda h, a: h == a),
        "away_win": chance(lambda h, a: h < a),
        "double_chance_1x": chance(lambda h, a: h >= a),
        "double_chance_12": chance(lambda h, a: h != a),
        "double_chance_x2": chance(lambda h, a: h <= a),
        "btts_yes": chance(lambda h, a: h > 0 and a > 0),
        "btts_no": chance(lambda h, a: h == 0 or a == 0),
        "home_clean_sheet": chance(lambda h, a: a == 0),
        "away_clean_sheet": chance(lambda h, a: h == 0),
        "home_win_to_nil": chance(lambda h, a: h > a and a == 0),
        "away_win_to_nil": chance(lambda h, a: a > h and h == 0),
    }
    for key, goals in OVER_THRESHOLDS.items():
        probs[key] = chance(lambda h, a, n=goals: h + a >= n)
        probs[key.replace("over_", "under_")] = chance(lambda h, a, n=goals: h + a < n)
        for side, getter in (("home", lambda h, a: h), ("away", lambda h, a: a)):
            probs[f"{side}_goals_{key}"] = chance(lambda h, a, n=goals, g=getter: g(h, a) >= n)
            probs[f"{side}_goals_{key.replace('over_', 'under_')}"] = chance(
                lambda h, a, n=goals, g=getter: g(h, a) < n
            )
    for margin in (1, 2):
        probs[f"home_win_by_{margin}"] = chance(lambda h, a, m=margin: h - a == m)
        probs[f"away_win_by_{margin}"] = chance(lambda h, a, m=margin: a - h == m)
    probs["home_win_by_3_plus"] = chance(lambda h, a: h - a >= 3)
    probs["away_win_by_3_plus"] = chance(lambda h, a: a - h >= 3)

    labels = {key: MARKET_LABELS.get(key, key) for key in probs}
    return probs, labels, grid


def expected_goals(
    *,
    base_home: float,
    base_away: float,
    attack_home: float,
    attack_away: float,
    defence_home: float,
    defence_away: float,
    form_home: float = 0.0,
    form_away: float = 0.0,
    delta_attack_home: float = 0.0,
    delta_attack_away: float = 0.0,
    delta_defence_home: float = 0.0,
    delta_defence_away: float = 0.0,
    gamma_attack: float = 0.8,
    gamma_defence: float = 0.7,
    gamma_form: float = 0.5,
) -> tuple[float, float]:
    """λ domicile/extérieur, en log-linéaire.

    `delta_*` sont des écarts de capacité de l'XI probable face à l'XI de
    référence (fusion). Si la composition est celle de référence, ils valent 0
    et le modèle se réduit exactement au modèle collectif.
    """
    log_home = (
        base_home + attack_home - defence_away
        + gamma_form * form_home
        + gamma_attack * delta_attack_home
        - gamma_defence * delta_defence_away
    )
    log_away = (
        base_away + attack_away - defence_home
        + gamma_form * form_away
        + gamma_attack * delta_attack_away
        - gamma_defence * delta_defence_home
    )
    home = math.exp(max(-4.0, min(2.0, log_home)))
    away = math.exp(max(-4.0, min(2.0, log_away)))
    return max(0.05, min(4.5, home)), max(0.05, min(4.5, away))


def estimate_rho(
    results: Sequence[Any], lambdas: Sequence[tuple[float, float]]
) -> float:
    """Estime ρ par maximum de vraisemblance sur une grille bornée.

    `results` doit exposer `home_goals`/`away_goals`, `lambdas` les λ associés.
    Sans échantillon suffisant, retourne 0 (Poisson indépendant).
    """
    if len(results) < 200 or len(results) != len(lambdas):
        return 0.0
    best_rho, best_ll = 0.0, -math.inf
    for step in range(-20, 21):
        rho = step * 0.01
        if not (RHO_BOUNDS[0] <= rho <= RHO_BOUNDS[1]):
            continue
        ll = 0.0
        for match, (lh, la) in zip(results, lambdas):
            h, a = int(match.home_goals), int(match.away_goals)
            base = poisson(h, lh) * poisson(a, la)
            adjusted = base * tau(h, a, lh, la, rho)
            ll += math.log(max(adjusted, 1e-12))
        if ll > best_ll:
            best_ll, best_rho = ll, rho
    return round(best_rho, 3)


def probability_interval(
    home_lambda: float,
    away_lambda: float,
    rho: float,
    *,
    sigma_home: float,
    sigma_away: float,
    samples: int = 300,
    seed: int = 0,
) -> dict[str, tuple[float, float]]:
    """Intervalle p5-p95 des probabilités 1N2 par Monte Carlo seedé."""
    rng = random.Random(seed)
    draws = []
    for _ in range(samples):
        lh = max(0.05, rng.gauss(home_lambda, max(1e-6, sigma_home)))
        la = max(0.05, rng.gauss(away_lambda, max(1e-6, sigma_away)))
        probs, _, _ = market_probabilities(lh, la, rho)
        draws.append(probs)
    intervals: dict[str, tuple[float, float]] = {}
    for key in ("home_win", "draw", "away_win", "over_2_5", "btts_yes"):
        values = sorted(d[key] for d in draws)
        if not values:
            continue
        low = values[int(0.05 * (len(values) - 1))]
        high = values[int(0.95 * (len(values) - 1))]
        intervals[key] = (round(low, 4), round(high, 4))
    return intervals


_TOTAL_LINE = re.compile(r"^(over|under)_(\d+)_(\d+)$")
_SIDE_LINE = re.compile(r"^(home|away)_goals_(over|under)_(\d+)_(\d+)$")
_WIN_BY = re.compile(r"^(home|away)_win_by_(\d+)(_plus)?$")


def _line(market: str) -> float | None:
    """Seuil décimal d'un marché `over_2_5` / `home_goals_under_1_5`."""
    match = _TOTAL_LINE.match(market) or _SIDE_LINE.match(market)
    if match is None:
        return None
    whole, half = match.groups()[-2], match.groups()[-1]
    return float(f"{whole}.{half}")


def selection_settles(market: str, selection: str, home: int, away: int) -> bool | None:
    """Règle de règlement d'une sélection. None si le marché est inconnu.

    Couvre tous les marchés que `market_probabilities` sait produire : un
    marché prédit mais non réglable rendrait le backtest incomplet.
    """
    total = home + away
    if market in {"home_clean_sheet", "away_clean_sheet"}:
        return (away == 0) if market == "home_clean_sheet" else (home == 0)
    if market in {"home_win_to_nil", "away_win_to_nil"}:
        if market == "home_win_to_nil":
            return home > away and away == 0
        return away > home and home == 0
    margin = _WIN_BY.match(market)
    if margin is not None:
        side, size, plus = margin.groups()
        difference = (home - away) if side == "home" else (away - home)
        return difference >= int(size) if plus else difference == int(size)
    side_line = _SIDE_LINE.match(market)
    if side_line is not None:
        side, direction, _, _ = side_line.groups()
        goals = home if side == "home" else away
        line = _line(market)
        return goals > line if direction == "over" else goals < line
    if market.startswith(("over_", "under_")):
        line = _line(market)
        if line is not None:
            return total > line if market.startswith("over_") else total < line
    if market in {"home_win", "draw", "away_win"}:
        actual = "home_win" if home > away else ("draw" if home == away else "away_win")
        return selection == actual
    if market == "btts_yes":
        return home > 0 and away > 0
    if market == "btts_no":
        return home == 0 or away == 0
    if market == "double_chance_1x":
        return home >= away
    if market == "double_chance_x2":
        return away >= home
    if market == "double_chance_12":
        return home != away
    return None
