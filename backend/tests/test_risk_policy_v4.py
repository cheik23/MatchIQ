"""Tests mathématiques du moteur de risque : Kelly, plafonds, exposition.

Chaque test vérifie une limite publiée dans la politique, sans dépendre de
l'ordre d'appel ni d'un état externe.
"""
from __future__ import annotations

import math

import pytest

from backend.app.v4 import risk


BANK = 1000.0


def test_full_kelly_formula_is_exact():
    # p=0.55, o=2.1 -> (0.55*2.1-1)/(2.1-1) = 0.14090909...
    assert risk.kelly_fraction(0.55, 2.1) == pytest.approx(0.14090909, abs=1e-8)
    # p=0.5, o=2.0 -> EV nulle -> Kelly nul.
    assert risk.kelly_fraction(0.5, 2.0) == pytest.approx(0.0, abs=1e-12)


def test_kelly_is_never_negative():
    assert risk.kelly_fraction(0.40, 2.0) == 0.0
    assert risk.kelly_fraction(0.30, 1.5) == 0.0


def test_invalid_inputs_produce_zero_kelly_and_stake():
    for probability, odd in [
        (0.0, 2.0), (1.0, 2.0), (-0.2, 2.0), (1.4, 2.0),
        (0.55, 1.0), (0.55, 0.9), (float("nan"), 2.0), (0.55, float("inf")),
    ]:
        assert risk.kelly_fraction(probability, odd) == 0.0
        result = risk.propose_stake(probability, odd, BANK)
        assert result["stake"] == 0.0
        assert result["recommendation_allowed"] is False


def test_fractional_kelly_is_a_fraction_of_kelly_not_of_bankroll():
    result = risk.propose_stake(0.60, 3.0, BANK, decision="value_candidate",
                                odds_state="fresh", value_eligible=True)
    full = (0.60 * 3.0 - 1.0) / (3.0 - 1.0)          # 0.40
    assert result["kelly_full_percent"] == pytest.approx(full * 100, abs=1e-3)
    assert result["kelly_fraction_used"] == 0.25
    # 25 % de Kelly = 10 % de bankroll, mais le plafond 2 % s'applique.
    assert result["kelly_applied_percent"] == pytest.approx(10.0, abs=1e-3)
    assert result["stake"] == pytest.approx(20.0)
    assert result["risk_percent"] == pytest.approx(2.0)
    assert result["limited_by"] is None


def test_single_stake_cap_is_never_exceeded_even_after_rounding():
    for probability, odd in [(0.9, 1.2), (0.75, 1.5), (0.99, 1.05), (0.55, 2.1)]:
        result = risk.propose_stake(probability, odd, 777.77,
                                    decision="value_candidate", odds_state="fresh",
                                    value_eligible=True)
        assert result["stake"] <= round(0.02 * 777.77, 2) + 1e-9
        assert result["stake"] <= 777.77


def test_negative_or_null_ev_never_produces_a_stake():
    null_ev = risk.propose_stake(0.5, 2.0, BANK, decision="value_candidate",
                                 odds_state="fresh", value_eligible=True)
    assert null_ev["stake"] == 0.0
    assert "esperance_insuffisante" in null_ev["reasons"]
    negative = risk.propose_stake(0.4, 2.0, BANK, decision="value_candidate",
                                  odds_state="fresh", value_eligible=True)
    assert negative["stake"] == 0.0
    assert "kelly_nul" in negative["reasons"]


def test_decision_gate_blocks_every_non_value_verdict():
    for verdict in ["avoid", "no_value", "no_odds", "value_unconfirmed", "unspecified", "watch"]:
        result = risk.propose_stake(0.60, 2.2, BANK, decision=verdict,
                                    odds_state="fresh", value_eligible=True)
        assert result["recommendation_allowed"] is False
        assert f"decision_non_eligible:{verdict}" in result["gating_reasons"]


def test_stale_odds_and_ineligible_value_block_the_recommendation():
    stale = risk.propose_stake(0.60, 2.2, BANK, decision="value_candidate",
                               odds_state="stale", value_eligible=True)
    assert stale["recommendation_allowed"] is False
    assert "cote_stale" in stale["gating_reasons"]

    unconfirmed = risk.propose_stake(0.60, 2.2, BANK, decision="value_candidate",
                                     odds_state="fresh", value_eligible=False)
    assert unconfirmed["recommendation_allowed"] is False
    assert "valeur_non_eligible" in unconfirmed["gating_reasons"]


def test_full_eligibility_allows_exactly_one_capped_stake():
    result = risk.propose_stake(0.60, 2.2, BANK, decision="value_candidate",
                                odds_state="fresh", value_eligible=True)
    assert result["recommendation_allowed"] is True
    assert result["allowed"] is True
    assert result["stake"] == pytest.approx(20.0)
    assert result["execution"] == "manual_only"


def test_zero_or_invalid_bankroll_never_produces_a_stake():
    for bankroll in [0.0, -100.0, math.nan]:
        result = risk.propose_stake(0.60, 2.5, bankroll, decision="value_candidate",
                                    odds_state="fresh", value_eligible=True)
        assert result["stake"] == 0.0
        assert result["recommendation_allowed"] is False
        assert "bankroll_invalide" in result["reasons"]


def test_match_exposure_caps_the_second_selection_of_the_same_match():
    first = risk.propose_stake(0.60, 2.2, BANK, decision="value_candidate",
                               odds_state="fresh", value_eligible=True)
    assert first["stake"] == 20.0
    second = risk.propose_stake(0.60, 2.2, BANK, decision="value_candidate",
                                odds_state="fresh", value_eligible=True,
                                match_exposure=first["stake"])
    assert second["stake"] == 0.0
    assert "exposition_match_saturee" in second["reasons"]
    assert second["recommendation_allowed"] is False


def test_match_capacity_is_partially_used_before_saturation():
    result = risk.propose_stake(0.60, 2.2, BANK, decision="value_candidate",
                                odds_state="fresh", value_eligible=True,
                                match_exposure=12.0)
    assert result["stake"] == pytest.approx(8.0)
    assert result["limited_by"] == "exposition_match"


def test_portfolio_exposure_caps_the_remaining_room():
    result = risk.propose_stake(0.60, 2.2, BANK, decision="value_candidate",
                                odds_state="fresh", value_eligible=True,
                                portfolio_exposure=93.0)
    assert result["stake"] == pytest.approx(7.0)
    assert result["limited_by"] == "exposition_portefeuille"
    saturated = risk.propose_stake(0.60, 2.2, BANK, decision="value_candidate",
                                   odds_state="fresh", value_eligible=True,
                                   portfolio_exposure=100.0)
    assert saturated["stake"] == 0.0
    assert "exposition_portefeuille_saturee" in saturated["reasons"]


def test_portfolio_total_cap_is_ten_percent():
    # Six sélections de 16 € = 96 € (9,6 %) : sous le plafond de 10 %, et
    # chacune sous le plafond de 2 % par rencontre (20 €).
    under = risk.portfolio_risk(
        [{"stake": 16, "match_id": f"m{i}"} for i in range(6)], BANK
    )
    assert under["allowed"] is True
    assert under["total_risk_percent"] == pytest.approx(9.6)
    over = risk.portfolio_risk(
        [{"stake": 16, "match_id": f"m{i}"} for i in range(7)], BANK
    )
    assert over["allowed"] is False
    assert "exposition_totale_depassee" in over["violations"]


def test_correlated_selections_on_one_match_are_grouped_and_capped():
    portfolio = risk.portfolio_risk([
        {"stake": 15, "match_id": "m1", "market": "home_win", "competition": "Ligue 1"},
        {"stake": 10, "match_id": "m1", "market": "over_2_5", "competition": "Ligue 1"},
        {"stake": 5, "match_id": "m2", "market": "btts_yes", "competition": "Ligue 1"},
    ], BANK)
    assert portfolio["exposure_by_match"]["m1"] == pytest.approx(25.0)
    assert "exposition_match_depassee" in portfolio["violations"]
    assert portfolio["exposure_by_competition"]["Ligue 1"] == pytest.approx(30.0)
    assert portfolio["correlation_note"]


def test_portfolio_accepts_plain_amounts_and_rejects_zero_bankroll():
    plain = risk.portfolio_risk([20, 15], BANK, max_total=0.05)
    assert plain["allowed"] is True
    assert plain["total_risk_percent"] == pytest.approx(3.5)
    assert plain["stakes_without_match_id"] == 2
    zero = risk.portfolio_risk([20], 0.0)
    assert zero["allowed"] is False
    assert "bankroll_invalide" in zero["violations"]


def test_drawdown_alert_threshold():
    quiet = risk.drawdown([100, 105, 103, 110])
    assert quiet["max_drawdown_percent"] == pytest.approx((105 - 103) / 105 * 100, abs=1e-3)
    assert quiet["alert"] is False
    deep = risk.drawdown([100, 120, 90, 130])
    assert deep["max_drawdown_percent"] == pytest.approx(25.0)
    assert deep["alert"] is True


def test_policy_is_explicit_and_manual_only():
    policy = risk.DEFAULT_POLICY.as_dict()
    assert policy["kelly_fraction"] == 0.25
    assert policy["max_stake_fraction"] == 0.02
    assert policy["max_portfolio_exposure_fraction"] == 0.10
    assert policy["max_match_exposure_fraction"] == 0.02
    assert policy["execution"] == "manual_only"
