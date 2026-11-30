from backend.app.v2.player_intelligence import (
    PlayerProfile,
    WindowStats,
    parse_stats,
)
from backend.app.v2.unified_context import select_xi


def profile(key, name, minutes, contribution, reliability=0.5, availability="unknown", expected=70):
    season = WindowStats(matches=10, minutes=minutes, starts=8, totals={"goals": 2})
    return PlayerProfile(
        player_key=key,
        display_name=name,
        position_group="midfielder",
        team_id="team-1",
        as_of="2026-11-29T12:00:00+00:00",
        windows={},
        season=season,
        per90={"goals": 0.2},
        contribution=contribution,
        reliability=reliability,
        uncertainty=0.2,
        regularity={},
        minutes_stability=0.8,
        availability=availability,
        start_probability=0.9,
        coverage={"metrics_available": 1, "metrics_expected": 2},
        recent_minutes_mean=expected,
        quality={
            "identity_confidence": 1.0,
            "source_quality": 0.9,
            "sample_reliability": reliability,
            "completeness": 0.5,
            "bounded_min": min(1.0, 0.9, reliability, 0.5),
        },
    )


def test_parse_stats_accepts_fpl_defensive_aliases():
    stats = parse_stats({
        "minutes": 90,
        "clearances_blocks_interceptions": 7,
        "recoveries": 4,
        "creativity": "12.5",
        "threat": "8.0",
    })
    assert stats["clearances"] == 7
    assert stats["recoveries"] == 4
    assert stats["creativity"] == 12.5
    assert stats["threat"] == 8.0
    assert stats["shots"] is None
    assert stats["key_passes"] is None


def test_identical_xi_carries_no_fusion_delta():
    players = [profile(f"p{i}", f"Joueur {i}", 900, 1.0) for i in range(11)]
    selection = select_xi(players)
    assert selection.identical is True
    assert selection.delta_ratio == 0.0
    assert selection.covered_slots == 11


def test_removing_an_influential_player_creates_a_negative_delta():
    players = [profile(f"p{i}", f"Joueur {i}", 900, 1.0) for i in range(11)]
    players[0] = profile("p0", "Joueur 0", 900, 1.0, availability="out")
    players.append(profile("p11", "Joueur 11", 800, 0.2))
    selection = select_xi(players)
    assert selection.identical is False
    assert selection.delta_ratio < 0
    assert any(change["direction"] == "out" for change in selection.changes)


def test_profile_quality_is_exposed_separately_from_source_confidence():
    value = profile("p1", "Joueur 1", 450, 1.0, reliability=0.25).as_dict()
    assert value["quality"]["identity_confidence"] == 1.0
    assert value["quality"]["source_quality"] == 0.9
    assert value["quality"]["sample_reliability"] == 0.25
    assert value["reliability"] == 0.25


def test_missing_metrics_stay_none():
    stats = parse_stats({"minutes": 90})
    assert stats["shots"] is None
    assert stats["interceptions"] is None
    assert stats["saves"] is None


def test_coverage_separates_resolved_fixtures_from_fpl_gameweeks():
    """`fixtures_with_player_stats` ne doit compter que les rencontres rattachées."""
    import sqlite3

    from backend.app.v2.player_registry import player_coverage

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE players (player_key TEXT, canonical_team_id TEXT,
                              position TEXT, position_group TEXT);
        CREATE TABLE player_season_stats (player_key TEXT);
        CREATE TABLE player_match_stats (fixture_external_id TEXT, fixture_key TEXT,
                                         player_key TEXT, stats_json TEXT,
                                         fixture_date TEXT, competition_name TEXT);
        INSERT INTO players VALUES ('a','t1','Midfielder','midfielder'),
                                   ('b',NULL,'Defender','defender');
        INSERT INTO player_match_stats VALUES ('fpl:1', NULL, 'a', '{\"minutes\":90}', '2026-08-01', 'PL'),
                                              ('fpl:1', NULL, 'b', '{\"minutes\":45}', '2026-08-01', 'PL'),
                                              ('fpl:99', 'k1', 'a', '{\"minutes\":90}', '2026-08-02', 'PL'),
                                              ('fpl:98', 'k1', 'b', '{\"minutes\":90}', '2026-08-02', 'PL'),
                                              ('fpl:97', 'k2', 'a', '{\"minutes\":10}', '2026-08-03', 'PL');
        """
    )
    coverage = player_coverage(conn)
    assert coverage["fixtures_with_player_stats"] == 2
    assert coverage["unresolved_gameweek_aggregates"] == 1
    assert coverage["player_stat_rows_without_fixture"] == 2
    assert coverage["player_match_stat_rows"] == 5
    conn.close()
