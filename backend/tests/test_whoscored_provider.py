from __future__ import annotations

from datetime import datetime, timezone
import json

import httpx
import pytest

from backend.app import whoscored_provider as provider


NOW = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)


def make_client(tmp_path, *, enabled=True, key="test-secret", budget=10, transport=None):
    config = provider.WhoScoredConfig(
        enabled=enabled,
        api_key=key,
        monthly_credit_budget=budget,
        ledger_path=tmp_path / "whoscored-usage.sqlite3",
    )
    return provider.WhoScoredClient(
        config,
        transport=transport,
        clock=lambda: NOW,
    )


def test_provider_is_disabled_by_default(tmp_path):
    client = make_client(tmp_path, enabled=False)
    try:
        with pytest.raises(provider.WhoScoredDisabledError):
            client.fetch_regions()
    finally:
        client.close()


def test_enabled_provider_requires_api_key(tmp_path):
    config = provider.WhoScoredConfig(
        enabled=True,
        api_key=None,
        monthly_credit_budget=10,
        ledger_path=tmp_path / "usage.sqlite3",
    )
    with pytest.raises(ValueError, match="API_KEY"):
        provider.WhoScoredClient(config)


def test_zero_budget_blocks_before_network_or_ledger_write(tmp_path):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"items": [], "credits_used": 1})

    client = make_client(
        tmp_path,
        budget=0,
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(provider.WhoScoredBudgetExceeded):
            client.fetch_regions()
        assert requests == []
        assert not (tmp_path / "whoscored-usage.sqlite3").exists()
    finally:
        client.close()


def test_regions_request_uses_key_and_persists_one_credit(tmp_path):
    def handler(request):
        assert request.url.path == "/whoscored/v1/regions"
        assert request.headers["x-api-key"] == "test-secret"
        return httpx.Response(
            200,
            json={
                "regions": [{"id": 252, "name": "England"}],
                "credits_used": 1,
                "cached": False,
                "fetched_at": "2026-11-30T10:00:00Z",
            },
        )

    client = make_client(tmp_path, budget=1, transport=httpx.MockTransport(handler))
    try:
        result = client.fetch_regions()
        assert result["source"] == "whoscored_api_sh"
        assert result["credits_used"] == 1
        assert result["data"]["regions"][0]["id"] == 252
        assert client.usage()["credits_used_this_month"] == 1
        assert client.usage()["credits_remaining"] == 0
        with pytest.raises(provider.WhoScoredBudgetExceeded):
            client.fetch_regions()
    finally:
        client.close()


def test_provider_error_releases_reserved_credit(tmp_path):
    def handler(request):
        return httpx.Response(503, json={"error": "temporarily unavailable"})

    client = make_client(tmp_path, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(provider.WhoScoredResponseError, match="503"):
            client.fetch_regions()
        assert client.usage()["credits_used_this_month"] == 0
    finally:
        client.close()


def test_invalid_endpoint_and_unknown_parameters_are_rejected(tmp_path):
    client = make_client(tmp_path)
    try:
        with pytest.raises(ValueError, match="non autorisé"):
            client.fetch("../match", id="123")
        with pytest.raises(ValueError, match="Paramètres non reconnus"):
            client.fetch_match(id="123", bypass=True)
        with pytest.raises(ValueError, match="stage_id"):
            client.fetch_fixtures()
        with pytest.raises(ValueError, match="au moins un filtre"):
            client.fetch_player_stats()
    finally:
        client.close()


def test_tournament_requires_pair_or_url(tmp_path):
    client = make_client(tmp_path)
    try:
        with pytest.raises(ValueError, match="region_id"):
            client.fetch_tournament(region_id=252)
    finally:
        client.close()


def test_player_stats_pages_stop_on_null_next_page(tmp_path, monkeypatch):
    original_client = httpx.Client
    requested_pages = []

    def handler(request):
        page = int(request.url.params.get("page", "1"))
        requested_pages.append(page)
        if page == 1:
            body = {"items": [{"player": "A"}], "next_page": 2, "credits_used": 1}
        else:
            body = {"items": [{"player": "B"}], "next_page": None, "credits_used": 1}
        return httpx.Response(200, json=body)

    def client_factory(**kwargs):
        kwargs.pop("transport", None)
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(provider.httpx, "Client", client_factory)
    client = make_client(tmp_path, budget=5)
    try:
        pages = client.fetch_all_player_stats_pages(
            stage_id="25544",
            category="offensive",
            max_pages=5,
        )
        assert requested_pages == [1, 2]
        assert len(pages) == 2
        assert pages[1]["data"]["items"][0]["player"] == "B"
        assert client.usage()["credits_used_this_month"] == 2
    finally:
        client.close()


def test_player_stats_pagination_has_a_hard_cap(tmp_path):
    client = make_client(tmp_path)
    try:
        with pytest.raises(ValueError, match="max_pages"):
            client.fetch_all_player_stats_pages(
                stage_id="25544",
                max_pages=101,
            )
    finally:
        client.close()


def test_config_from_env_defaults_to_disabled_and_zero_budget(monkeypatch):
    monkeypatch.delenv("MATCHIQ_WHOSCORED_ENABLED", raising=False)
    monkeypatch.delenv("MATCHIQ_WHOSCORED_API_KEY", raising=False)
    monkeypatch.delenv("MATCHIQ_WHOSCORED_MONTHLY_CREDITS", raising=False)
    config = provider.WhoScoredConfig.from_env()
    assert config.enabled is False
    assert config.api_key is None
    assert config.monthly_credit_budget == 0


def test_bad_base_url_is_rejected(tmp_path):
    config = provider.WhoScoredConfig(
        enabled=False,
        monthly_credit_budget=0,
        ledger_path=tmp_path / "usage.sqlite3",
        base_url="http://example.invalid",
    )
    with pytest.raises(ValueError, match="HTTPS"):
        provider.WhoScoredClient(config)
