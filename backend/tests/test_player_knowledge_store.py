import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.app.player_knowledge import ensure_schema, _save_squad, _save_fixture_stats


class PlayerKnowledgeStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = sqlite3.connect(Path(self.tmp.name) / "players.sqlite3")
        self.db.row_factory = sqlite3.Row
        ensure_schema(self.db)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_squad_upsert_is_idempotent_and_keeps_source_id(self):
        count, missing = _save_squad(
            self.db,
            team_id="tm_demo",
            team_name="Demo FC",
            players=[{"id": "pl_demo", "name": "Demo Player", "position": "Forward"}],
            source_label="wikidata-cc0",
        )
        self.db.commit()
        self.assertEqual((count, missing), (1, 0))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM players").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM player_team_memberships").fetchone()[0], 1)
        _save_squad(
            self.db,
            team_id="tm_demo",
            team_name="Demo FC",
            players=[{"id": "pl_demo", "name": "Demo Player", "position": "Forward"}],
            source_label="wikidata-cc0",
        )
        self.db.commit()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM players").fetchone()[0], 1)

    def test_fixture_statistics_persist_and_aggregate(self):
        fixture = {
            "id": "fx_demo", "date": "2026-10-31T15:00:00Z",
            "league": {"id": "lg_demo", "name": "Demo League", "season": 2026},
        }
        saved = _save_fixture_stats(
            self.db,
            fixture=fixture,
            rows=[{"player": {"id": "pl_demo", "name": "Demo Player"}, "goals": 1, "assists": 1, "minutes": 90, "rating": "8.1"}],
        )
        self.db.commit()
        self.assertEqual(saved, 1)
        row = self.db.execute("SELECT metrics_json FROM player_season_stats").fetchone()
        metrics = json.loads(row[0])
        self.assertEqual(metrics["goals"], 1)
        self.assertEqual(metrics["assists"], 1)
        self.assertEqual(metrics["average_rating"], 8.1)


if __name__ == "__main__":
    unittest.main()
