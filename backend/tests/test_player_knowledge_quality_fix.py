import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.app.player_knowledge import (
    _save_fixture_stats,
    _save_squad,
    _upsert_player,
    ensure_schema,
)


class PlayerKnowledgeQualityFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = sqlite3.connect(Path(self.tmp.name) / "players.sqlite3")
        self.db.row_factory = sqlite3.Row
        ensure_schema(self.db)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_kickoffapi_prefers_native_player_koid_and_rejects_coach_namespace(self):
        key = _upsert_player(
            self.db,
            "kickoffapi",
            {
                "id": "ch_bad-alias",
                "koId": "pl_real-player",
                "name": "Z. Medley",
                "photo": "https://images.kickoffapi.com/images/coaches/ch_bad-alias.webp",
            },
            source_label="fixture-stats",
        )
        self.assertEqual(key, "kickoffapi:pl_real-player")
        row = self.db.execute(
            "SELECT player_key, photo_url, entity_type FROM players WHERE player_key=?",
            (key,),
        ).fetchone()
        self.assertEqual(row["entity_type"], "player")
        self.assertIsNone(row["photo_url"])
        self.assertIsNone(
            _upsert_player(self.db, "kickoffapi", {"id": "ch_only", "name": "Coach only"})
        )

    def test_squad_links_are_not_marked_as_confirmed_current(self):
        saved, missing = _save_squad(
            self.db,
            team_id="tm_demo",
            team_name="Demo FC",
            players=[
                {"id": "pl_player", "name": "Demo Player", "position": "Forward"},
                {"id": "ch_coach", "name": "Demo Coach"},
            ],
            source_label="wikidata",
        )
        self.assertEqual((saved, missing), (1, 1))
        row = self.db.execute(
            "SELECT membership_status, is_current_confirmed FROM player_team_memberships"
        ).fetchone()
        self.assertEqual(row["membership_status"], "unverified_association")
        self.assertEqual(row["is_current_confirmed"], 0)

    def test_fixture_stats_use_koid_and_unwrap_statistics_array(self):
        fixture = {
            "id": "fx_demo",
            "date": "2026-10-31T15:00:00Z",
            "league": {"id": "lg_demo", "name": "Demo League", "season": 2026},
        }
        saved = _save_fixture_stats(
            self.db,
            fixture=fixture,
            rows=[
                {
                    "player": {
                        "id": "ch_bad-alias",
                        "koId": "pl_real-player",
                        "name": "Z. Medley",
                        "photo": "https://images.kickoffapi.com/images/coaches/ch_bad-alias.webp",
                    },
                    "team": {"name": "Demo FC"},
                    "statistics": [
                        {
                            "games": {"minutes": 85, "rating": "7.4"},
                            "goals": {"total": 2, "assists": 1, "saves": 0},
                            "shots": {"total": 4, "on": 3},
                            "passes": {"total": 30, "accuracy": "24"},
                            "duels": {"won": 5, "total": 8},
                            "cards": {"yellow": 1, "red": 0},
                        }
                    ],
                }
            ],
        )
        self.assertEqual(saved, 1)
        stat = self.db.execute(
            "SELECT player_key FROM player_match_stats"
        ).fetchone()
        self.assertEqual(stat["player_key"], "kickoffapi:pl_real-player")
        season = self.db.execute(
            "SELECT metrics_json FROM player_season_stats WHERE player_key=?",
            ("kickoffapi:pl_real-player",),
        ).fetchone()
        metrics = json.loads(season["metrics_json"])
        self.assertEqual(metrics["goals"], 2)
        self.assertEqual(metrics["assists"], 1)
        self.assertEqual(metrics["minutes"], 85)
        self.assertEqual(metrics["shots_on_target"], 3)
        self.assertEqual(metrics["duels_won"], 5)
        self.assertEqual(metrics["yellow_cards"], 1)
        self.assertEqual(metrics["average_rating"], 7.4)

    def test_v1_database_migration_rekeys_legacy_ch_stats_without_deleting_alias(self):
        old_key = "kickoffapi:ch_old-alias"
        self.db.execute(
            """INSERT INTO players(
                 player_key, display_name, created_at, updated_at, last_seen_at
               ) VALUES (?, 'Z. Medley', '2026-11-02', '2026-11-02', '2026-11-02')""",
            (old_key,),
        )
        raw = {
            "player": {
                "id": "ch_old-alias",
                "koId": "pl_migrated-player",
                "name": "Z. Medley",
                "photo": "https://images.kickoffapi.com/images/coaches/ch_old-alias.webp",
            },
            "team": {"name": "Demo FC"},
            "statistics": [
                {"games": {"minutes": 90, "rating": "8.0"}, "goals": {"total": 1, "assists": 0}}
            ],
        }
        self.db.execute(
            """INSERT INTO player_match_stats(
                 source, fixture_external_id, player_key, fixture_date,
                 competition_id, competition_name, season, team_name,
                 stats_json, raw_json, captured_at
               ) VALUES ('kickoffapi', 'fx_old', ?, '2026-10-31', 'lg_demo',
                         'Demo League', 2026, 'Demo FC', ?, ?, '2026-11-02')""",
            (old_key, json.dumps(raw), json.dumps(raw)),
        )
        # Simulate the schema version created by the first Player Knowledge release.
        self.db.execute("DELETE FROM matchiq_player_schema WHERE version>=2")
        self.db.execute(
            "INSERT OR IGNORE INTO matchiq_player_schema(version, installed_at) VALUES (1, '2026-11-02')"
        )
        self.db.commit()

        ensure_schema(self.db)

        stat = self.db.execute("SELECT player_key FROM player_match_stats").fetchone()
        self.assertEqual(stat["player_key"], "kickoffapi:pl_migrated-player")
        old = self.db.execute(
            "SELECT entity_type, canonical_player_key FROM players WHERE player_key=?",
            (old_key,),
        ).fetchone()
        self.assertEqual(old["entity_type"], "legacy_alias")
        self.assertEqual(old["canonical_player_key"], "kickoffapi:pl_migrated-player")
        canonical = self.db.execute(
            "SELECT photo_url FROM players WHERE player_key='kickoffapi:pl_migrated-player'"
        ).fetchone()
        self.assertIsNone(canonical["photo_url"])
        season = self.db.execute(
            "SELECT metrics_json FROM player_season_stats WHERE player_key='kickoffapi:pl_migrated-player'"
        ).fetchone()
        self.assertIsNotNone(season)
        self.assertEqual(json.loads(season["metrics_json"])["goals"], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM players WHERE player_key=?", (old_key,)).fetchone()[0], 1)
        ensure_schema(self.db)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM player_identity_migration_audit").fetchone()[0],
            1,
        )


if __name__ == "__main__":
    unittest.main()
