import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from backend.app.player_knowledge import (
    _fixture_stats_recently_checked,
    ensure_schema,
)


class EmptyFixtureStatsCooldownTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        ensure_schema(self.db)
        self.now = datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.db.close()

    def add_state(self, age_days, details, status="success"):
        checked = self.now - timedelta(days=age_days)
        self.db.execute(
            """
            INSERT INTO player_sync_state(
                source, job_key, last_success_at, last_status, details_json
            ) VALUES ('kickoffapi', ?, ?, ?, ?)
            """,
            (
                "fixture_stats:fx_test",
                checked.isoformat(),
                status,
                json.dumps(details),
            ),
        )
        self.db.commit()

    def test_old_empty_response_is_cached_for_seven_days(self):
        self.add_state(1, {"rows_returned": 0})
        self.assertTrue(
            _fixture_stats_recently_checked(
                self.db, "fx_test", now=self.now
            )
        )

    def test_nonempty_response_with_zero_saved_rows_is_cached(self):
        self.add_state(1, {"rows_returned": 20, "rows_saved": 0})
        self.assertTrue(
            _fixture_stats_recently_checked(
                self.db, "fx_test", now=self.now
            )
        )

    def test_empty_response_can_be_retried_after_seven_days(self):
        self.add_state(8, {"rows_returned": 0})
        self.assertFalse(
            _fixture_stats_recently_checked(
                self.db, "fx_test", now=self.now
            )
        )

    def test_saved_statistics_are_not_treated_as_empty(self):
        self.add_state(1, {"rows_returned": 20, "rows_saved": 20})
        self.assertFalse(
            _fixture_stats_recently_checked(
                self.db, "fx_test", now=self.now
            )
        )

    def test_failed_request_is_not_cached_as_empty_success(self):
        self.add_state(1, {"rows_returned": 0}, status="error")
        self.assertFalse(
            _fixture_stats_recently_checked(
                self.db, "fx_test", now=self.now
            )
        )


if __name__ == "__main__":
    unittest.main()
