import unittest
from unittest.mock import patch

from backend.app import kickoffapi_provider as provider


class KickoffPaginationRegressionTests(unittest.TestCase):
    def test_follows_cursor_and_counts_every_page(self):
        pages = [
            (
                {
                    "data": [{"id": "fx_1"}],
                    "meta": {"source": "owned", "nextCursor": "cursor_2"},
                },
                {"http_status": 200},
            ),
            (
                {
                    "data": [{"id": "fx_2"}],
                    "meta": {"source": "canonical", "nextCursor": None},
                },
                {"http_status": 200},
            ),
        ]

        with patch.object(provider, "request", side_effect=pages) as mocked:
            fixtures, metadata = provider.fetch_fixtures(
                "2026-10-01", "2026-12-01", paginate=True
            )

        self.assertEqual(
            [row["id"] for row in fixtures], ["fx_1", "fx_2"]
        )
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(
            mocked.call_args_list[1].args[1]["cursor"], "cursor_2"
        )
        self.assertEqual(metadata["api_requests_used"], 2)
        self.assertEqual(metadata["pages_fetched"], 2)
        self.assertTrue(metadata["pagination_complete"])
        self.assertEqual(metadata["api_meta"]["source"], "mixed")

    def test_empty_page_ends_pagination(self):
        pages = [
            (
                {
                    "data": [{"id": "fx_1"}],
                    "meta": {"source": "owned", "nextCursor": "cursor_2"},
                },
                {"http_status": 200},
            ),
            (
                {
                    "data": [],
                    "meta": {"source": "owned", "nextCursor": "cursor_3"},
                },
                {"http_status": 200},
            ),
        ]

        with patch.object(provider, "request", side_effect=pages) as mocked:
            fixtures, metadata = provider.fetch_fixtures(
                "2026-10-01", "2026-12-01", paginate=True
            )

        self.assertEqual(len(fixtures), 1)
        self.assertEqual(mocked.call_count, 2)
        self.assertTrue(metadata["pagination_complete"])

    def test_max_pages_marks_result_incomplete(self):
        page = (
            {
                "data": [{"id": "fx_1"}],
                "meta": {"source": "owned", "nextCursor": "cursor_2"},
            },
            {"http_status": 200},
        )

        with patch.object(provider, "request", return_value=page) as mocked:
            fixtures, metadata = provider.fetch_fixtures(
                "2026-10-01", "2026-12-01",
                paginate=True, max_pages=1,
            )

        self.assertEqual(len(fixtures), 1)
        self.assertEqual(mocked.call_count, 1)
        self.assertFalse(metadata["pagination_complete"])
        self.assertEqual(metadata["next_cursor"], "cursor_2")

    def test_default_mode_preserves_single_page_behavior(self):
        payload = {
            "data": [{"id": "fx_1"}],
            "meta": {"source": "owned", "nextCursor": "cursor_2"},
        }

        with patch.object(
            provider, "request",
            return_value=(payload, {"http_status": 200}),
        ) as mocked:
            fixtures, metadata = provider.fetch_fixtures(
                "2026-10-01", "2026-12-01"
            )

        self.assertEqual(len(fixtures), 1)
        self.assertEqual(mocked.call_count, 1)
        self.assertNotIn("cursor", mocked.call_args.args[1])
        self.assertEqual(metadata["api_meta"]["source"], "owned")


if __name__ == "__main__":
    unittest.main()
