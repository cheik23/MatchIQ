from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend.app import kickoffapi_provider
from backend.app import matchiq_cross_source as cross


class CrossSourceTests(unittest.TestCase):
    def test_fixture_match_requires_same_home_away_and_close_kickoff(self):
        kickoff = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        local = {
            "home_team": "Paris FC", "away_team": "Olympique Lyonnais", "kickoff": kickoff,
        }
        exact = {
            "home": {"name": "Paris FC"}, "away": {"name": "Lyon"}, "date": kickoff,
        }
        reversed_fixture = {
            "home": {"name": "Lyon"}, "away": {"name": "Paris FC"}, "date": kickoff,
        }
        far_fixture = {
            "home": {"name": "Paris FC"}, "away": {"name": "Lyon"},
            "date": (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat(),
        }
        self.assertTrue(cross._match_fixture(local, exact))
        self.assertFalse(cross._match_fixture(local, reversed_fixture))
        self.assertFalse(cross._match_fixture(local, far_fixture))

    def test_lineup_consensus_detects_conflict_and_partial(self):
        kickoff_rows = [
            {"team": {"name": "Paris FC"}, "startXI": [{"player": {"name": "Alex Martin"}}]},
            {"team": {"name": "Lyon"}, "startXI": [{"player": {"name": "Sam Lee"}}]},
        ]
        same_rows = [
            {"team": {"name": "Paris FC"}, "startXI": [{"player": {"name": "Alex Martin"}}]},
            {"team": {"name": "Lyon"}, "startXI": [{"player": {"name": "Sam Lee"}}]},
        ]
        conflict_rows = [
            {"team": {"name": "Paris FC"}, "startXI": [{"player": {"name": "Alex Martin"}}, {"player": {"name": "New Player"}}]},
            {"team": {"name": "Lyon"}, "startXI": [{"player": {"name": "Sam Lee"}}]},
        ]
        good = cross._compare_lineups({
            "kickoffapi": {"status": "fresh", "data": kickoff_rows},
            "api_football": {"status": "fresh", "data": same_rows},
        })
        conflict = cross._compare_lineups({
            "kickoffapi": {"status": "fresh", "data": kickoff_rows},
            "api_football": {"status": "fresh", "data": conflict_rows},
        })
        self.assertEqual(good["status"], "cross_source_agreement")
        self.assertEqual(conflict["status"], "source_conflict")
        partial = cross._compare_lineups({
            "kickoffapi": {"status": "fresh", "data": kickoff_rows},
            "api_football": {"status": "fresh", "data": same_rows[:1]},
        })
        self.assertEqual(partial["status"], "partial_agreement")

    def test_absences_merge_preserves_provider_and_does_not_overclaim(self):
        kickoff = {"status": "fresh", "data": [
            {"player": {"name": "Alex Martin"}, "type": "Hamstring Injury", "_matchiq_team_name": "Paris FC"}
        ]}
        api_football = {"status": "fresh", "data": [
            {"player": {"name": "Alex Martin", "reason": "Hamstring Injury"},
             "team": {"name": "Paris FC"}}
        ]}
        result = cross._merge_absences({"kickoffapi": kickoff, "api_football": api_football})
        self.assertEqual(result["status"], "reported")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(set(result["items"][0]["sources"]), {"kickoffapi", "api_football"})
        self.assertEqual(result["items"][0]["cross_source_status"], "reported_by_multiple_sources")
        self.assertIn("nom normalisé", result["message"])

    def test_enrichment_links_providers_and_reuses_shared_fixture_lookup(self):
        now = datetime.now(timezone.utc)
        kickoff = (now + timedelta(minutes=45)).isoformat()
        match = {
            "id": "espn:fixture-777", "home_team": "Paris FC", "away_team": "Lyon",
            "kickoff": kickoff, "competition": "France · Ligue 1",
        }
        fixture = {
            "id": "fx_test777", "date": kickoff, "source": "owned",
            "home": {"id": "tm_home", "name": "Paris FC"},
            "away": {"id": "tm_away", "name": "Lyon"},
        }
        same_lineups = [
            {"team": {"id": "tm_home", "name": "Paris FC"}, "formation": "4-3-3",
             "startXI": [{"player": {"name": "Alex Martin"}}], "substitutes": []},
            {"team": {"id": "tm_away", "name": "Lyon"}, "formation": "4-2-3-1",
             "startXI": [{"player": {"name": "Sam Lee"}}], "substitutes": []},
        ]

        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "matchiq.sqlite3"
            cross.register_source_link(db, match["id"], "api_football", "123456", method="test", confidence=1.0)
            with patch.object(kickoffapi_provider, "is_configured", return_value=True), \
                 patch.object(kickoffapi_provider, "fetch_fixtures", return_value=([fixture], {"rate_limit_daily_remaining": 94, "api_meta": {"source": "owned"}})) as fixture_lookup, \
                 patch.object(kickoffapi_provider, "fetch_lineups", return_value=(same_lineups, {})), \
                 patch.object(kickoffapi_provider, "fetch_sidelined", side_effect=[
                     ([{"player": {"name": "Alex Martin"}, "type": "Hamstring Injury"}], {}),
                     ([], {}),
                 ]), \
                 patch("backend.app.api_football_provider.is_configured", return_value=True), \
                 patch("backend.app.api_football_provider.fetch_fixture_lineups", return_value=(same_lineups, {})), \
                 patch("backend.app.api_football_provider.fetch_fixture_injuries", return_value=([
                     {"player": {"name": "Alex Martin", "type": "Missing Fixture", "reason": "Hamstring Injury"},
                      "team": {"name": "Paris FC"}}
                 ], {})):
                result = cross.enrich_match_data(match, db, depth="expert")
                # Same date-window fixture list is reused for a second match in the same day.
                second = dict(match, id="openligadb:fixture-888")
                second_result = cross.enrich_match_data(second, db, depth="expert")

            self.assertEqual(fixture_lookup.call_count, 1)
            self.assertEqual(second_result["cross_source_linking"]["kickoffapi"]["status"], "linked_elsewhere")
            self.assertEqual(cross.get_source_links(db, second["id"]), [])
            self.assertEqual(result["cross_source_linking"]["kickoffapi"]["status"], "linked")
            self.assertEqual(result["lineup_consensus"]["status"], "cross_source_agreement")
            self.assertEqual(result["absences"]["status"], "reported")
            self.assertEqual(result["absences"]["items"][0]["team"], "Paris FC")
            self.assertEqual(result["absences"]["items"][0]["cross_source_status"], "reported_by_multiple_sources")
            links = cross.get_source_links(db, match["id"])
            self.assertEqual({row["provider"] for row in links}, {"kickoffapi", "api_football"})


    def test_failed_provider_call_is_negative_cached_for_chat_retries(self):
        calls = {"count": 0}
        def fail_once():
            calls["count"] += 1
            raise RuntimeError("temporary provider failure")
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "cache.sqlite3"
            first = cross._cached_call(db, "match-1", "kickoffapi", "lineups", 3600, fail_once)
            second = cross._cached_call(db, "match-1", "kickoffapi", "lineups", 3600, fail_once)
        self.assertEqual(first["status"], "error")
        self.assertEqual(second["status"], "error")
        self.assertTrue(second["cached"])
        self.assertEqual(calls["count"], 1)

    def test_source_fixture_identifier_cannot_be_reassigned(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "links.sqlite3"
            self.assertTrue(cross.register_source_link(db, "match-A", "kickoffapi", "fx_1", method="test"))
            self.assertFalse(cross.register_source_link(db, "match-B", "kickoffapi", "fx_1", method="test"))
            self.assertEqual([x["match_id"] for x in cross.get_source_links(db, "match-A")], ["match-A"])
            self.assertEqual(cross.get_source_links(db, "match-B"), [])


    def test_absences_without_team_are_not_cross_merged(self):
        left = {"status": "fresh", "data": [{"player": {"name": "Alex Martin"}, "type": "injury"}]}
        right = {"status": "fresh", "data": [{"player": {"name": "Alex Martin"}, "type": "injury"}]}
        result = cross._merge_absences({"kickoffapi": left, "api_football": right})
        self.assertEqual(len(result["items"]), 2)
        self.assertTrue(all(item["cross_source_status"] == "reported_by_one_source" for item in result["items"]))

    def test_same_team_sidelined_cache_is_shared_across_match_reports(self):
        calls = {"count": 0}
        def fetch_team_absences():
            calls["count"] += 1
            return ([{"player": {"name": "Alex Martin"}}], {"source": "fake"})
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "cache.sqlite3"
            first = cross._cached_call(db, "match-1", "kickoffapi", "sidelined", 4 * 3600,
                fetch_team_absences, cache_identity="team:tm_123")
            second = cross._cached_call(db, "match-2", "kickoffapi", "sidelined", 4 * 3600,
                fetch_team_absences, cache_identity="team:tm_123")
        self.assertEqual(first["status"], "fresh")
        self.assertEqual(second["status"], "cached")
        self.assertEqual(calls["count"], 1)


if __name__ == "__main__":
    unittest.main()
