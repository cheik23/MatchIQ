import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend.app.betting_simulation import (
    ManualOddsInput, PlaceBetInput, SelectionInput, _analytics, _create_bet,
    _save_manual_odds, _settle_selection, _update_manual_odds, _manual_odds_comparisons,
    ManualOddsUpdateInput, ensure_schema, import_legacy_data,
)


class SimulationBettingTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        ensure_schema(self.db)

    def tearDown(self):
        self.db.close()

    def test_manual_legacy_import_is_idempotent_and_preserves_balance(self):
        old = [{
            "id": "VIRT-1", "date": "2026-11-01T12:00:00Z",
            "odds": 2.0, "stake": 10, "potentialGain": 20,
            "status": "En cours", "selections": [{
                "matchId": "m1", "matchTitle": "A - B",
                "selection": "A", "odd": 2.0, "source": "local",
            }],
        }]
        first = import_legacy_data(self.db, 990, old)
        second = import_legacy_data(self.db, 990, old)
        self.assertEqual(first["imported_count"], 1)
        self.assertTrue(first["balance_imported"])
        self.assertEqual(second["imported_count"], 0)
        self.assertEqual(second["already_present_count"], 1)
        self.assertEqual(
            self.db.execute("SELECT available_balance FROM matchiq_simulation_wallet WHERE id=1").fetchone()[0],
            990.0,
        )

    def test_invalid_legacy_ticket_does_not_inflate_inferred_initial_balance(self):
        result = import_legacy_data(self.db, 990, [{
            "id": "BROKEN", "stake": 50, "odds": 2.0,
            "potentialGain": 100, "status": "Gagné", "selections": [],
        }])
        self.assertEqual(result["rejected_count"], 1)
        wallet = self.db.execute(
            "SELECT initial_balance, available_balance FROM matchiq_simulation_wallet WHERE id=1"
        ).fetchone()
        self.assertEqual(wallet["initial_balance"], 990.0)
        self.assertEqual(wallet["available_balance"], 990.0)

    def test_legacy_won_ticket_without_potential_field_uses_odds_for_payout(self):
        old = [{
            "id": "OLD-WIN", "date": "2026-11-01T12:00:00Z",
            "stake": 10, "odds": 2.0, "status": "Gagné",
            "selections": [{"matchTitle": "A - B", "selection": "A", "odd": 2.0}],
        }]
        result = import_legacy_data(self.db, 1010, old)
        self.assertEqual(result["imported_count"], 1)
        bet = self.db.execute("SELECT payout FROM matchiq_simulation_bets").fetchone()
        self.assertEqual(bet["payout"], 20.0)
        self.assertEqual(_analytics(self.db)["profit"], 10.0)

    def test_same_match_cannot_be_multiplied_inside_accumulator(self):
        payload = PlaceBetInput(stake=5, selections=[
            SelectionInput(match_id="match-1", match_title="Paris FC - Lyon", kickoff="2026-11-10T20:00:00Z", market="1N2", selection="1", odd=2.0),
            SelectionInput(match_id="match-1", match_title="Paris FC - Lyon", kickoff="2026-11-10T20:00:00Z", market="Total buts", selection="Plus de 2,5", odd=1.8),
        ])
        with self.assertRaises(HTTPException) as raised:
            _create_bet(self.db, payload)
        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(
            self.db.execute("SELECT available_balance FROM matchiq_simulation_wallet WHERE id=1").fetchone()[0],
            1000.0,
        )

    def test_same_custom_fixture_is_detected_without_match_id(self):
        payload = PlaceBetInput(stake=5, selections=[
            SelectionInput(match_title="Paris FC - Lyon", kickoff="2026-11-10T20:00:00+01:00", market="1N2", selection="1", odd=2.0),
            SelectionInput(match_title="Paris FC – Lyon", kickoff="2026-11-10T19:00:00Z", market="Total buts", selection="Plus de 2,5", odd=1.8),
        ])
        with self.assertRaises(HTTPException) as raised:
            _create_bet(self.db, payload)
        self.assertEqual(raised.exception.status_code, 422)

    def test_post_kickoff_manual_capture_is_not_compared_to_pre_match_model(self):
        self.db.execute("CREATE TABLE matches (id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT, home_score INTEGER, away_score INTEGER)")
        self.db.execute("CREATE TABLE historical_matches (id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT, home_score INTEGER, away_score INTEGER)")
        self.db.execute("INSERT INTO matches VALUES ('m-live','Ligue 1','Paris FC','Lyon','2026-11-02T20:00:00+01:00',NULL,NULL)")
        _save_manual_odds(self.db, ManualOddsInput(
            match_id="m-live", match_title="Paris FC - Lyon", home_team="Paris FC", away_team="Lyon",
            kickoff="2026-11-02T20:00:00+01:00", market="1N2", selection="1", decimal_odd=2.0,
        ))
        rows = [dict(row) for row in self.db.execute("SELECT * FROM matchiq_manual_odds")]
        result = _manual_odds_comparisons(
            self.db, rows,
            prediction_builder=lambda match, history: {"market_probabilities": {"home_win": 0.6}},
        )[0]
        self.assertEqual(result["comparison_status"], "capture_after_kickoff")
        self.assertIsNone(result["model_probability"])
        self.assertIsNone(result["exploratory_expected_return_percent"])

    def test_manual_winamax_odds_are_saved_as_independent_captures(self):
        first = _save_manual_odds(self.db, ManualOddsInput(
            match_title="Paris - Lyon", bookmaker="Winamax", market="Total buts",
            selection="Plus de 2,5", line="2,5", decimal_odd=1.87,
        ))
        second = _save_manual_odds(self.db, ManualOddsInput(
            match_title="Paris - Lyon", bookmaker="Winamax", market="Total buts",
            selection="Plus de 2,5", line="2,5", decimal_odd=1.95,
        ))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(first["source"], "manual")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM matchiq_manual_odds").fetchone()[0], 2)

    def test_accumulator_reserves_stake_and_pays_when_all_legs_win(self):
        payload = PlaceBetInput(stake=10, selections=[
            SelectionInput(match_title="A - B", market="1N2", selection="A", odd=2.0),
            SelectionInput(match_title="C - D", market="Over/Under", selection="Over 2.5", odd=1.5),
        ])
        bet_id = _create_bet(self.db, payload)
        self.assertAlmostEqual(
            self.db.execute("SELECT available_balance FROM matchiq_simulation_wallet WHERE id=1").fetchone()[0],
            990.0,
        )
        ids = [r[0] for r in self.db.execute(
            "SELECT selection_id FROM matchiq_simulation_selections WHERE bet_id=? ORDER BY ordinal", (bet_id,)
        )]
        _settle_selection(self.db, bet_id, ids[0], "won", None)
        _settle_selection(self.db, bet_id, ids[1], "won", None)
        bet = self.db.execute("SELECT status, payout FROM matchiq_simulation_bets WHERE bet_id=?", (bet_id,)).fetchone()
        self.assertEqual(bet["status"], "won")
        self.assertAlmostEqual(bet["payout"], 30.0)
        self.assertAlmostEqual(
            self.db.execute("SELECT available_balance FROM matchiq_simulation_wallet WHERE id=1").fetchone()[0],
            1020.0,
        )

    def test_lost_leg_keeps_other_legs_settleable_without_wallet_change(self):
        payload = PlaceBetInput(stake=5, selections=[
            SelectionInput(match_title="A - B", market="1N2", selection="A", odd=2.0),
            SelectionInput(match_title="C - D", market="1N2", selection="C", odd=2.0),
        ])
        bet_id = _create_bet(self.db, payload)
        ids = [r[0] for r in self.db.execute(
            "SELECT selection_id FROM matchiq_simulation_selections WHERE bet_id=? ORDER BY ordinal", (bet_id,)
        )]
        _settle_selection(self.db, bet_id, ids[0], "lost", "Score final différent")
        row = self.db.execute("SELECT status, payout FROM matchiq_simulation_bets WHERE bet_id=?", (bet_id,)).fetchone()
        self.assertEqual(row["status"], "lost")
        self.assertEqual(row["payout"], 0)
        leg2 = self.db.execute("SELECT status FROM matchiq_simulation_selections WHERE selection_id=?", (ids[1],)).fetchone()[0]
        self.assertEqual(leg2, "pending")
        balance_after_loss = self.db.execute("SELECT available_balance FROM matchiq_simulation_wallet WHERE id=1").fetchone()[0]
        _settle_selection(self.db, bet_id, ids[1], "won", "Cette autre sélection aurait gagné")
        leg2_after = self.db.execute("SELECT status FROM matchiq_simulation_selections WHERE selection_id=?", (ids[1],)).fetchone()[0]
        self.assertEqual(leg2_after, "won")
        self.assertEqual(self.db.execute("SELECT status FROM matchiq_simulation_bets WHERE bet_id=?", (bet_id,)).fetchone()[0], "lost")
        self.assertEqual(self.db.execute("SELECT available_balance FROM matchiq_simulation_wallet WHERE id=1").fetchone()[0], balance_after_loss)

    def test_void_selection_is_removed_from_accumulator_odds(self):
        payload = PlaceBetInput(stake=10, selections=[
            SelectionInput(match_title="A - B", market="1N2", selection="A", odd=2.0),
            SelectionInput(match_title="C - D", market="1N2", selection="C", odd=3.0),
        ])
        bet_id = _create_bet(self.db, payload)
        ids = [r[0] for r in self.db.execute(
            "SELECT selection_id FROM matchiq_simulation_selections WHERE bet_id=? ORDER BY ordinal", (bet_id,)
        )]
        _settle_selection(self.db, bet_id, ids[0], "void", "Match annulé")
        _settle_selection(self.db, bet_id, ids[1], "won", None)
        row = self.db.execute("SELECT status, payout FROM matchiq_simulation_bets WHERE bet_id=?", (bet_id,)).fetchone()
        self.assertEqual(row["status"], "won")
        self.assertAlmostEqual(row["payout"], 30.0)

    def test_manual_1x2_comparison_is_exploratory_not_authorized(self):
        # Coup d'envoi futur : la comparaison pré-match reste testable quelle que
        # soit la date d'exécution (aucune date figée dans le passé).
        kickoff = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        self.db.execute("CREATE TABLE matches (id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT, home_score INTEGER, away_score INTEGER)")
        self.db.execute("CREATE TABLE historical_matches (id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT, home_score INTEGER, away_score INTEGER)")
        self.db.execute("INSERT INTO matches VALUES ('m1','Ligue 1','Paris FC','Lyon',?,NULL,NULL)", (kickoff,))
        _save_manual_odds(self.db, ManualOddsInput(
            match_id="m1", match_title="Paris FC - Lyon", home_team="Paris FC", away_team="Lyon",
            kickoff=kickoff, market="1N2", selection="1", decimal_odd=2.0,
        ))
        rows = [dict(row) for row in self.db.execute("SELECT * FROM matchiq_manual_odds")]
        result = _manual_odds_comparisons(
            self.db, rows,
            prediction_builder=lambda match, history: {"market_probabilities": {"home_win": 0.6, "draw": 0.2, "away_win": 0.2}},
        )[0]
        self.assertEqual(result["comparison_status"], "exploratory_1x2")
        self.assertEqual(result["model_probability"], 0.6)
        self.assertEqual(result["exploratory_expected_return_percent"], 20.0)
        self.assertFalse(result["value_bet_permitted"])

    def test_non_1x2_market_is_never_given_an_invented_probability(self):
        kickoff = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        self.db.execute("CREATE TABLE matches (id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT, home_score INTEGER, away_score INTEGER)")
        self.db.execute("CREATE TABLE historical_matches (id TEXT PRIMARY KEY, competition TEXT, home_team TEXT, away_team TEXT, kickoff TEXT, home_score INTEGER, away_score INTEGER)")
        self.db.execute("INSERT INTO matches VALUES ('m1','Ligue 1','Paris FC','Lyon',?,NULL,NULL)", (kickoff,))
        _save_manual_odds(self.db, ManualOddsInput(
            match_id="m1", match_title="Paris FC - Lyon", home_team="Paris FC", away_team="Lyon",
            kickoff=kickoff, market="Total buts", selection="Plus de 2,5", line="2,5", decimal_odd=1.9,
        ))
        rows = [dict(row) for row in self.db.execute("SELECT * FROM matchiq_manual_odds")]
        result = _manual_odds_comparisons(
            self.db, rows,
            prediction_builder=lambda match, history: {"market_probabilities": {"home_win": 0.6, "draw": 0.2, "away_win": 0.2}},
        )[0]
        self.assertEqual(result["comparison_status"], "market_not_comparable")
        self.assertIsNone(result["model_probability"])
        self.assertFalse(result["value_bet_permitted"])

    def test_manual_odds_edit_keeps_revision_and_existing_ticket_price(self):
        capture = _save_manual_odds(self.db, ManualOddsInput(
            match_title="Paris FC - Lyon", market="1N2", selection="1", decimal_odd=1.9,
        ))
        bet_id = _create_bet(self.db, PlaceBetInput(stake=5, selections=[
            SelectionInput(match_title="Paris FC - Lyon", market="1N2", selection="1", odd=1.9,
                bookmaker="Winamax", odds_source="Winamax · saisie manuelle", odds_capture_id=capture["id"]),
        ]))
        updated = _update_manual_odds(self.db, capture["id"], ManualOddsUpdateInput(
            decimal_odd=2.1, reason="Correction après vérification du ticket",
        ))
        self.assertEqual(updated["decimal_odd"], 2.1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM matchiq_manual_odds_revisions").fetchone()[0], 1)
        revision = self.db.execute("SELECT old_decimal_odd, new_decimal_odd, changed_at FROM matchiq_manual_odds_revisions WHERE odds_id=?", (capture["id"],)).fetchone()
        self.assertEqual(revision["old_decimal_odd"], 1.9)
        self.assertEqual(revision["new_decimal_odd"], 2.1)
        self.assertTrue(revision["changed_at"])
        self.assertEqual(updated["captured_at"], capture["captured_at"])
        frozen_ticket_odd = self.db.execute(
            "SELECT decimal_odd FROM matchiq_simulation_selections WHERE bet_id=?", (bet_id,)
        ).fetchone()[0]
        self.assertEqual(frozen_ticket_odd, 1.9)

    def test_analytics_excludes_pending_stakes_from_roi(self):
        payload = PlaceBetInput(stake=10, selections=[
            SelectionInput(match_title="A - B", market="1N2", selection="A", odd=2.0),
        ])
        _create_bet(self.db, payload)
        metrics = _analytics(self.db)
        self.assertEqual(metrics["pending_bets"], 1)
        self.assertEqual(metrics["total_staked_settled"], 0)
        self.assertIsNone(metrics["roi_percent"])

    def test_legacy_ticket_with_unparseable_odds_and_return_uses_valid_selection_prices(self):
        old = [{
            "id": "VIRT-BAD-PRICE", "date": "2026-11-01T12:00:00Z",
            "odds": "not-a-number", "stake": 10, "potentialGain": "unknown",
            "status": "Gagné", "selections": [{
                "matchId": "m1", "matchTitle": "A - B",
                "selection": "A", "odd": 2.0, "source": "local",
            }],
        }]
        result = import_legacy_data(self.db, 990, old)
        self.assertEqual(result["imported_count"], 1)
        row = self.db.execute(
            "SELECT total_odds, potential_return, payout, status FROM matchiq_simulation_bets"
        ).fetchone()
        self.assertEqual(row["total_odds"], 2.0)
        self.assertEqual(row["potential_return"], 20.0)
        self.assertEqual(row["payout"], 20.0)
        self.assertEqual(row["status"], "won")
        wallet = self.db.execute(
            "SELECT initial_balance, available_balance FROM matchiq_simulation_wallet WHERE id=1"
        ).fetchone()
        self.assertEqual(wallet["initial_balance"], 980.0)
        self.assertEqual(wallet["available_balance"], 990.0)

    def test_duplicate_legacy_ticket_id_is_not_counted_twice_in_wallet_inference(self):
        ticket = {
            "id": "VIRT-DUPLICATE", "date": "2026-11-01T12:00:00Z",
            "odds": 2.0, "stake": 10, "potentialGain": 20,
            "status": "En cours", "selections": [{
                "matchId": "m1", "matchTitle": "A - B",
                "selection": "A", "odd": 2.0,
            }],
        }
        result = import_legacy_data(self.db, 990, [ticket, dict(ticket)])
        self.assertEqual(result["imported_count"], 1)
        self.assertEqual(result["already_present_count"], 1)
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM matchiq_simulation_bets"
        ).fetchone()[0], 1)
        wallet = self.db.execute(
            "SELECT initial_balance FROM matchiq_simulation_wallet WHERE id=1"
        ).fetchone()[0]
        self.assertEqual(wallet, 1000.0)

    def test_completed_legacy_migration_does_not_import_a_new_legacy_tab_ticket(self):
        first = [{
            "id": "VIRT-FIRST", "date": "2026-11-01T12:00:00Z",
            "odds": 2.0, "stake": 10, "potentialGain": 20,
            "status": "En cours", "selections": [{
                "matchId": "m1", "matchTitle": "A - B", "selection": "A", "odd": 2.0,
            }],
        }]
        import_legacy_data(self.db, 990, first)
        second = [{
            "id": "VIRT-OLD-TAB", "date": "2026-11-01T13:00:00Z",
            "odds": 2.0, "stake": 10, "potentialGain": 20,
            "status": "En cours", "selections": [{
                "matchId": "m2", "matchTitle": "C - D", "selection": "C", "odd": 2.0,
            }],
        }]
        result = import_legacy_data(self.db, 980, second)
        self.assertEqual(result["imported_count"], 0)
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM matchiq_simulation_bets"
        ).fetchone()[0], 1)
        self.assertEqual(self.db.execute(
            "SELECT available_balance FROM matchiq_simulation_wallet WHERE id=1"
        ).fetchone()[0], 990.0)


    def test_capture_reference_is_validated_before_wallet_debit(self):
        capture = _save_manual_odds(self.db, ManualOddsInput(
            match_id="m1",
            match_title="A - B",
            bookmaker="Winamax",
            market="1N2",
            selection="1",
            decimal_odd=1.9,
        ))

        base = {
            "match_id": "m1",
            "match_title": "A - B",
            "market": "1N2",
            "selection": "1",
            "odd": 1.9,
            "bookmaker": "Winamax",
            "odds_capture_id": capture["id"],
        }

        invalid_cases = [
            ("cote différente", {"odd": 2.0}),
            ("marché différent", {"market": "Total buts"}),
            ("sélection différente", {"selection": "N"}),
            ("match différent", {"match_id": "m2"}),
            ("capture inexistante", {"odds_capture_id": 999999}),
        ]

        for label, changes in invalid_cases:
            values = dict(base)
            values.update(changes)

            with self.subTest(cas=label):
                payload = PlaceBetInput(
                    stake=5,
                    selections=[SelectionInput(**values)],
                )

                with self.assertRaises(HTTPException) as raised:
                    _create_bet(self.db, payload)

                self.assertEqual(raised.exception.status_code, 422)

        self.assertEqual(
            self.db.execute(
                "SELECT available_balance FROM matchiq_simulation_wallet WHERE id=1"
            ).fetchone()[0],
            1000.0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM matchiq_simulation_bets"
            ).fetchone()[0],
            0,
        )

    def test_valid_capture_is_preserved_in_simulated_ticket(self):
        capture = _save_manual_odds(self.db, ManualOddsInput(
            match_id="m1",
            match_title="A - B",
            bookmaker="Winamax",
            market="1N2",
            selection="1",
            decimal_odd=1.9,
        ))

        payload = PlaceBetInput(stake=5, selections=[
            SelectionInput(
                match_id="m1",
                match_title="A - B",
                market="1N2",
                selection="1",
                odd=1.9,
                odds_capture_id=capture["id"],
            )
        ])

        bet_id = _create_bet(self.db, payload)

        row = self.db.execute(
            """
            SELECT match_id, bookmaker, odds_source,
                   odds_capture_id, decimal_odd
            FROM matchiq_simulation_selections
            WHERE bet_id=?
            """,
            (bet_id,),
        ).fetchone()

        self.assertEqual(row["match_id"], "m1")
        self.assertEqual(row["bookmaker"], "Winamax")
        self.assertEqual(row["odds_capture_id"], capture["id"])
        self.assertEqual(row["decimal_odd"], 1.9)
        self.assertEqual(row["odds_source"], "Winamax · saisie manuelle")


if __name__ == "__main__":
    unittest.main()
