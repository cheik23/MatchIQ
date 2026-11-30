from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app import api_football_provider as api_football
from backend.app import kickoffapi_provider as kickoff


class _FakeResponse:
    status_code = 200
    headers = {
        "X-Request-Id": "test-request",
        "X-RateLimit-Remaining": "29",
        "X-RateLimit-Daily-Remaining": "96",
        "X-RateLimit-Daily-Limit": "100",
    }

    def json(self):
        return {"data": [{"id": "fx_1"}], "meta": {"source": "test"}}


class FreeProviderClientTests(unittest.TestCase):
    def test_kickoff_request_keeps_key_in_header_and_tracks_local_quota(self):
        with tempfile.TemporaryDirectory() as temp:
            usage = Path(temp) / "usage"
            with patch.dict(os.environ, {"KICKOFF_API_KEY": "test-secret"}), \
                 patch.object(kickoff, "USAGE_DIR", usage), \
                 patch.object(kickoff, "MIN_REQUEST_INTERVAL_SECONDS", 0), \
                 patch.object(kickoff.httpx, "get", return_value=_FakeResponse()) as get:
                payload, metadata = kickoff.request("fixtures", {"live": "all"})
            self.assertEqual(payload["data"][0]["id"], "fx_1")
            headers = get.call_args.kwargs["headers"]
            self.assertEqual(headers["x-api-key"], "test-secret")
            self.assertNotIn("test-secret", json.dumps(metadata))
            state_files = list(usage.glob("usage_*.json"))
            self.assertEqual(len(state_files), 1)
            self.assertEqual(json.loads(state_files[0].read_text())["requests"], 1)

    def test_kickoff_missing_key_does_not_spend_local_quota(self):
        with tempfile.TemporaryDirectory() as temp:
            usage = Path(temp) / "usage"
            with patch.dict(os.environ, {}, clear=True), \
                 patch.object(kickoff, "KEY_PATH", Path(temp) / "missing"), \
                 patch.object(kickoff, "USAGE_DIR", usage):
                with self.assertRaises(kickoff.KickoffAPIError):
                    kickoff.request("fixtures", {"live": "all"})
            self.assertFalse(usage.exists())

    def test_kickoff_local_daily_cap_stops_before_network(self):
        with tempfile.TemporaryDirectory() as temp:
            usage = Path(temp)
            day = kickoff.datetime.now(kickoff.timezone.utc).date().isoformat()
            usage.mkdir(exist_ok=True)
            (usage / f"usage_{day}.json").write_text(json.dumps({"date": day, "requests": kickoff.LOCAL_DAILY_LIMIT}))
            with patch.object(kickoff, "USAGE_DIR", usage), \
                 patch.object(kickoff, "MIN_REQUEST_INTERVAL_SECONDS", 0):
                with self.assertRaises(kickoff.KickoffAPIError) as caught:
                    kickoff._claim_local_request()
            self.assertEqual(caught.exception.code, "MATCHIQ_LOCAL_DAILY_LIMIT")

    def test_api_football_detail_methods_use_only_the_expected_fixture_endpoints(self):
        calls = []
        def fake(endpoint, params):
            calls.append((endpoint, params))
            return {"items": [{"fixture": {"id": 77}}], "daily_quota_remaining": 90, "requests_today": 2}
        with patch.object(api_football, "_request_detail", side_effect=fake):
            lineups, lineups_meta = api_football.fetch_fixture_lineups("77")
            injuries, injuries_meta = api_football.fetch_fixture_injuries("77")
        self.assertEqual(calls, [("fixtures/lineups", {"fixture": "77"}), ("injuries", {"fixture": "77"})])
        self.assertEqual(lineups[0]["fixture"]["id"], 77)
        self.assertEqual(injuries[0]["fixture"]["id"], 77)
        self.assertEqual(lineups_meta["source"], "API-Football")
        self.assertEqual(injuries_meta["source"], "API-Football")

    def test_api_football_detail_rejects_non_numeric_fixture_ids_before_network(self):
        with patch.object(api_football, "_request_detail") as request:
            with self.assertRaises(api_football.ApiFootballError):
                api_football.fetch_fixture_lineups("fx_123")
            request.assert_not_called()


    def test_kickoff_fixture_lookup_uses_date_window_not_live_only_filter(self):
        with patch.object(kickoff, "request", return_value=({"data": [{"id": "fx_2"}], "meta": {"source": "test"}}, {"http_status": 200})) as request:
            fixtures, metadata = kickoff.fetch_fixtures("2026-11-02", "2026-11-04")
        self.assertEqual(fixtures[0]["id"], "fx_2")
        self.assertEqual(request.call_args.args[0], "fixtures")
        params = request.call_args.args[1]
        self.assertEqual(params["from"], "2026-11-02")
        self.assertEqual(params["to"], "2026-11-04")
        self.assertNotIn("live", params)


if __name__ == "__main__":
    unittest.main()
