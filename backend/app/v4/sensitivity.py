"""Sensibilité EV reproductible et explicable.

Une grille doit toujours afficher sa probabilité de référence. Mélanger une
probabilité de base et une ligne décalée produit un chiffre vrai mais mal
attribué : c'est exactement ce qui s'est produit dans l'ancien rapport.
"""
from __future__ import annotations

from typing import Any


def ev_percent(probability: float, odd: float) -> float:
    return round((float(probability) * float(odd) - 1.0) * 100, 4)


def sensitivity_grid(
    probability: float,
    odd: float,
    *,
    probability_steps: tuple[float, ...] = (-0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03),
    odd_steps: tuple[float, ...] = (-0.15, 0.0, 0.15),
) -> dict[str, Any]:
    rows = []
    for p_delta in probability_steps:
        p = max(0.0, min(1.0, float(probability) + p_delta))
        for odd_delta in odd_steps:
            o = max(1.01, float(odd) + odd_delta)
            rows.append({
                "probability": round(p, 6),
                "probability_delta": round(p_delta, 6),
                "odd": round(o, 3),
                "odd_delta": round(odd_delta, 3),
                "expected_value_percent": ev_percent(p, o),
                "stake_allowed": (p * o - 1.0) > 0.03,
            })
    return {
        "baseline_probability": round(float(probability), 6),
        "baseline_odd": round(float(odd), 3),
        "baseline_ev_percent": ev_percent(probability, odd),
        "probability_steps": list(probability_steps),
        "odd_steps": list(odd_steps),
        "rows": rows,
    }


def explain_legacy_discrepancy(
    audited_probability: float,
    legacy_reference_probability: float,
    odd: float,
    *,
    probability_delta: float = -0.03,
    odd_delta: float = -0.15,
) -> dict[str, Any]:
    """Compare la grille auditée à la ligne réellement utilisée par l'ancien rapport."""
    audited_p = float(audited_probability) + probability_delta
    legacy_p = float(legacy_reference_probability) + probability_delta
    audited_o = float(odd) + odd_delta
    return {
        "audited_probability": round(float(audited_probability), 6),
        "legacy_reference_probability": round(float(legacy_reference_probability), 6),
        "probability_delta": round(probability_delta, 6),
        "odd": round(float(odd) + odd_delta, 3),
        "audited_ev_percent": ev_percent(audited_p, audited_o),
        "legacy_ev_percent": ev_percent(legacy_p, audited_o),
        "audited_probability_at_delta": round(audited_p, 6),
        "legacy_probability_at_delta": round(legacy_p, 6),
        "cause": (
            "L'ancien rapport a appliqué -3 points à 26,1043 %, pas à 26,6574 %. "
            "Le chiffre 4,89 % est donc correct pour 23,1043 %, mais ne répond pas "
            "à la question posée sur la base auditée de 26,6574 %."
        ),
    }