from __future__ import annotations

from backend.app.api_football_odds_provider import extract_odds_snapshots
from backend.app.v3.identity import classify_groups


def _row(row_id, source, home_score, away_score):
    return {
        "id": row_id,
        "competition": "Angleterre · Premier League",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "kickoff": "2026-11-10T15:00:00+00:00",
        "home_score": home_score,
        "away_score": away_score,
        "data_source": source,
    }


def test_same_score_duplicate_gets_canonical_but_divergence_is_isolated():
    groups = classify_groups([
        _row("openfootball:1", "openfootball", 2, 1),
        _row("football-data-org:2", "football_data_org", 2, 1),
        _row("openfootball:3", "openfootball", 3, 1),
        _row("consolidated:4", "consolidated:espn", 2, 1),
    ])
    assert len(groups) == 1
    group = groups[0]
    assert group["status"] == "conflict_score_isolated"
    assert group["canonical_id"] is None
    assert group["scores"] == [[2, 1], [3, 1]]


def test_odds_snapshots_keep_each_bookmaker_and_selection():
    payload = {
        "response": [{
            "teams": {"home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}},
            "update": "2026-11-29T05:00:00+00:00",
            "bookmakers": [
                {"name": "Book A", "bets": [{"name": "Match Winner", "values": [
                    {"value": "Home", "odd": "2.10"},
                    {"value": "Draw", "odd": "3.40"},
                    {"value": "Away", "odd": "3.80"},
                ]}]},
                {"name": "Book B", "bets": [{"name": "1X2", "values": [
                    {"value": "Home", "odd": "2.05"},
                    {"value": "Draw", "odd": "3.50"},
                    {"value": "Away", "odd": "3.70"},
                ]}]},
            ],
        }]
    }
    snapshots = extract_odds_snapshots(
        payload, fixture_id="123", home_team="Arsenal", away_team="Chelsea",
        captured_at="2026-11-29T05:01:00+00:00",
    )
    assert len(snapshots) == 6
    assert {item["bookmaker"] for item in snapshots} == {"Book A", "Book B"}
    assert {item["selection"] for item in snapshots} == {"home", "draw", "away"}
    assert all(item["kind"] == "pre_match" for item in snapshots)
    assert all(item["published_at"] == "2026-11-29T05:00:00+00:00" for item in snapshots)


def test_odds_snapshots_extend_to_double_chance_totals_and_btts():
    payload = {
        "response": [{
            "teams": {"home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}},
            "bookmakers": [{"name": "Book A", "bets": [
                {"name": "Double Chance", "values": [
                    {"value": "Home/Draw", "odd": "1.40"},
                    {"value": "Home/Away", "odd": "1.30"},
                    {"value": "Draw/Away", "odd": "1.55"},
                ]},
                {"name": "Goals Over/Under", "values": [
                    {"value": "Over 1.5", "odd": "1.20"},
                    {"value": "Under 1.5", "odd": "4.50"},
                    {"value": "Over 2.5", "odd": "1.75"},
                    {"value": "Under 2.5", "odd": "2.05"},
                ]},
                {"name": "Both Teams Score", "values": [
                    {"value": "Yes", "odd": "1.80"},
                    {"value": "No", "odd": "1.95"},
                ]},
            ]}],
        }]
    }
    snapshots = extract_odds_snapshots(
        payload, fixture_id="123", home_team="Arsenal", away_team="Chelsea",
        captured_at="2026-11-29T05:01:00+00:00",
    )
    assert len(snapshots) == 9
    assert {item["market"] for item in snapshots} == {
        "double_chance", "over_under", "btts"
    }
    assert {item["line"] for item in snapshots if item["market"] == "over_under"} == {"1.5", "2.5"}
