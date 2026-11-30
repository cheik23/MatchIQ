import sqlite3

import pytest

from backend.app import strikerapi_budget as budget


def test_success_updates_balance_and_monthly_usage(tmp_path):
    db = tmp_path / "budget.sqlite3"
    reservation, _ = budget.reserve(
        db, tool="get_schedule", cache_key="schedule:7d",
        estimated_credits=2,
    )
    budget.finish(
        db, reservation, success=True, estimated_credits=2,
        metadata={"credits_used": 2, "credits_remaining": 497},
    )
    state = budget.snapshot(db)

    assert state["known_provider_balance"] == 497
    assert state["spent_by_matchiq_this_month"] == 2
    assert state["spent_by_matchiq_today"] == 2
    assert state["spendable_now"] <= 15


def test_provider_reserve_prevents_last_credits_being_spent(tmp_path):
    db = tmp_path / "budget.sqlite3"
    budget.snapshot(db)

    with sqlite3.connect(db) as conn:
        conn.execute("""
            UPDATE matchiq_strikerapi_budget_state
            SET known_remaining=101
            WHERE singleton=1
        """)

    with pytest.raises(budget.StrikerBudgetExceeded):
        budget.reserve(
            db, tool="get_schedule", cache_key="last-credit",
            estimated_credits=2,
        )


def test_daily_cap_blocks_a_fourth_five_credit_call(tmp_path):
    db = tmp_path / "budget.sqlite3"
    balance = 499

    for index in range(3):
        reservation, _ = budget.reserve(
            db, tool="get_game", cache_key=f"game:{index}",
            estimated_credits=5,
        )
        balance -= 5
        budget.finish(
            db, reservation, success=True, estimated_credits=5,
            metadata={"credits_used": 5, "credits_remaining": balance},
        )

    with pytest.raises(budget.StrikerBudgetExceeded):
        budget.reserve(
            db, tool="get_game", cache_key="game:fourth",
            estimated_credits=5,
        )

def test_failed_call_uses_provider_reported_charge_when_available(tmp_path):
    db = tmp_path / "budget.sqlite3"
    reservation, _ = budget.reserve(
        db, tool="get_odds", cache_key="odds:123", estimated_credits=5,
    )
    budget.finish(
        db, reservation, success=False, estimated_credits=5,
        metadata={"http_status": 422, "credits_used": 3, "credits_remaining": 481},
    )

    state = budget.snapshot(db)
    assert state["known_provider_balance"] == 481
    assert state["spent_by_matchiq_today"] == 3
    assert state["spent_by_matchiq_this_month"] == 3

    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT charged_credits, status, provider_remaining "
            "FROM matchiq_strikerapi_budget_calls"
        ).fetchone()
    assert row == (3, "failed_charged", 481)


def test_failed_call_without_credit_headers_remains_conservative(tmp_path):
    db = tmp_path / "budget.sqlite3"
    reservation, _ = budget.reserve(
        db, tool="get_odds", cache_key="odds:unknown", estimated_credits=5,
    )
    budget.finish(
        db, reservation, success=False, estimated_credits=5, metadata={"http_status": 401},
    )

    state = budget.snapshot(db)
    assert state["known_provider_balance"] == 499
    assert state["spent_by_matchiq_today"] == 5

    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT charged_credits, status FROM matchiq_strikerapi_budget_calls"
        ).fetchone()
    assert row == (5, "unknown")


def test_server_error_is_recorded_as_refunded_without_debit(tmp_path):
    db = tmp_path / "budget.sqlite3"
    reservation, _ = budget.reserve(db, tool="get_odds", cache_key="odds:503", estimated_credits=5)
    budget.finish(db, reservation, success=False, estimated_credits=5,
                  metadata={"http_status": 503, "error_message": "Service unavailable"})
    state = budget.snapshot(db)
    assert state["spent_by_matchiq_today"] == 0
    assert state["known_provider_balance"] == 499
    assert state["recent_calls"][0]["status"] == "failed_refunded"
    assert state["recent_calls"][0]["error_http_status"] == 503
    assert state["recent_calls"][0]["error_message"] == "Service unavailable"


def test_client_error_without_credit_headers_remains_unknown(tmp_path):
    db = tmp_path / "budget.sqlite3"
    reservation, _ = budget.reserve(db, tool="get_odds", cache_key="odds:422", estimated_credits=5)
    budget.finish(db, reservation, success=False, estimated_credits=5,
                  metadata={"http_status": 422, "error_message": "Invalid game id"})
    state = budget.snapshot(db)
    assert state["spent_by_matchiq_today"] == 5
    assert state["recent_calls"][0]["status"] == "unknown"
    assert state["recent_calls"][0]["error_http_status"] == 422


def test_failed_call_uses_actual_provider_credit_header_over_estimate(tmp_path):
    db = tmp_path / "budget.sqlite3"
    reservation, _ = budget.reserve(db, tool="get_odds", cache_key="odds:actual", estimated_credits=5)
    budget.finish(db, reservation, success=False, estimated_credits=5,
                  metadata={"http_status": 422, "credits_used": 2, "credits_remaining": 497})
    state = budget.snapshot(db)
    assert state["spent_by_matchiq_today"] == 2
    assert state["known_provider_balance"] == 497
    assert state["recent_calls"][0]["status"] == "failed_charged"


def test_same_pending_or_recent_failed_request_is_suppressed(tmp_path):
    db = tmp_path / "retry-cooldown.sqlite3"
    reservation, _ = budget.reserve(
        db, tool="get_odds", cache_key="get_odds:{\"game_id\":\"123\"}",
        estimated_credits=5,
    )
    with pytest.raises(budget.StrikerBudgetExceeded, match="Anti-répétition"):
        budget.reserve(
            db, tool="get_odds", cache_key="get_odds:{\"game_id\":\"123\"}",
            estimated_credits=5,
        )

    budget.finish(
        db, reservation, success=False, estimated_credits=5,
        metadata={"http_status": 422, "error_message": "Invalid game id"},
    )
    blocked = budget.retry_block(
        db, tool="get_odds", cache_key="get_odds:{\"game_id\":\"123\"}",
    )
    assert blocked is not None
    assert blocked["blocked"] is True
    assert blocked["retry_after_seconds"] > 0

    with pytest.raises(budget.StrikerBudgetExceeded, match="Anti-répétition"):
        budget.reserve(
            db, tool="get_odds", cache_key="get_odds:{\"game_id\":\"123\"}",
            estimated_credits=5,
        )


def test_explicit_confirmed_retry_bypasses_failed_call_cooldown(tmp_path):
    db = tmp_path / "retry-confirmed.sqlite3"
    reservation, _ = budget.reserve(
        db, tool="get_odds", cache_key="odds:confirmed", estimated_credits=5,
    )
    budget.finish(
        db, reservation, success=False, estimated_credits=5,
        metadata={"http_status": 422, "error_message": "Invalid game id"},
    )
    second, _ = budget.reserve(
        db, tool="get_odds", cache_key="odds:confirmed", estimated_credits=5,
        allow_retry=True,
    )
    assert second


def test_http_429_has_longer_retry_cooldown(tmp_path):
    db = tmp_path / "retry-429.sqlite3"
    reservation, _ = budget.reserve(
        db, tool="get_odds", cache_key="odds:limited", estimated_credits=5,
    )
    budget.finish(
        db, reservation, success=False, estimated_credits=5,
        metadata={"http_status": 429, "error_message": "Rate limited"},
    )
    blocked = budget.retry_block(db, tool="get_odds", cache_key="odds:limited")
    assert blocked["retry_after_seconds"] > 900

