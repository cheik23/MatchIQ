import sqlite3
from datetime import datetime, timezone

import pytest

from backend.app.match_identity import normalize_source
from backend.app.strikerapi_automation import automatic_enrich_match
from backend.app.strikerapi_identity import (
    StrikerAPIIdentityError,
    find_registered_game_id,
    register_verified_game_id,
)


def _database(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE matches (
            id TEXT PRIMARY KEY, competition TEXT NOT NULL,
            home_team TEXT NOT NULL, away_team TEXT NOT NULL,
            kickoff TEXT NOT NULL, home_score INTEGER, away_score INTEGER,
            data_source TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE matchiq_match_sources (
            entity_type TEXT NOT NULL, match_id TEXT NOT NULL,
            source TEXT NOT NULL, source_label TEXT NOT NULL,
            external_id TEXT NOT NULL, source_scope TEXT,
            identifier_kind TEXT NOT NULL, registered_at TEXT NOT NULL,
            last_seen_at TEXT, record_updated_at TEXT,
            PRIMARY KEY(entity_type, source, external_id),
            UNIQUE(entity_type, match_id, source)
        );
        CREATE TABLE matchiq_match_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL, match_id TEXT NOT NULL,
            source TEXT NOT NULL, source_label TEXT NOT NULL,
            external_id TEXT NOT NULL, field_name TEXT NOT NULL,
            value_json TEXT NOT NULL, observed_at TEXT NOT NULL,
            record_updated_at TEXT,
            observation_kind TEXT NOT NULL DEFAULT 'baseline'
        );
        CREATE TABLE matchiq_match_conflicts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL, match_id TEXT NOT NULL,
            field_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            details_json TEXT NOT NULL, detected_at TEXT NOT NULL,
            resolved_at TEXT, resolution_source TEXT,
            resolution_value_json TEXT
        );
    """)
    conn.execute("""
        INSERT INTO matches (
            id, competition, home_team, away_team, kickoff,
            home_score, away_score, data_source, updated_at
        ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?)
    """, (
        "espn-eng.1-401878762", "Europe · Premier League",
        "Newcastle United", "Everton", "2026-11-02T20:00:00+00:00",
        "espn", "2026-10-31T19:22:46+00:00",
    ))
    conn.commit()
    conn.close()


def _match():
    return {
        "id": "espn-eng.1-401878762",
        "competition": "Europe · Premier League",
        "home_team": "Newcastle United",
        "away_team": "Everton",
        "kickoff": "2026-11-02T20:00:00+00:00",
        "home_score": None,
        "away_score": None,
    }


def _game(game_id="striker-401", *, home="Newcastle United", away="Everton"):
    return {
        "game_id": game_id,
        "starts_at": "2026-11-02T20:00:00+00:00",
        "status": "scheduled",
        "home": {"name": home, "score": None},
        "away": {"name": away, "score": None},
        "books": [{"provider": "ExampleBook"}],
    }


def test_strikerapi_source_names_are_canonical():
    assert normalize_source("StrikerAPI") == "strikerapi"
    assert normalize_source("Striker API") == "strikerapi"
    assert normalize_source("strikerapi") == "strikerapi"


def test_verified_game_id_is_persisted_without_fake_observations(tmp_path):
    db = tmp_path / "matchiq.sqlite3"
    _database(db)

    result = register_verified_game_id(
        db, _match(), _game(), source_scope="english_premier_league_default"
    )

    assert result["status"] == "registered"
    assert result["backup_path"]
    conn = sqlite3.connect(db)
    link = conn.execute("""
        SELECT source, external_id, source_scope, identifier_kind
        FROM matchiq_match_sources
        WHERE match_id = ?
    """, (_match()["id"],)).fetchone()
    observations = conn.execute(
        "SELECT COUNT(*) FROM matchiq_match_observations"
    ).fetchone()[0]
    conn.close()
    assert link == (
        "strikerapi", "striker-401",
        "english_premier_league_default", "provider_id",
    )
    assert observations == 0


def test_registered_id_is_reused_and_same_registration_is_idempotent(tmp_path):
    db = tmp_path / "matchiq.sqlite3"
    _database(db)
    register_verified_game_id(
        db, _match(), _game(), source_scope="english_premier_league_default"
    )

    assert find_registered_game_id(
        db, _match(), source_scope="english_premier_league_default"
    ) == "striker-401"
    repeated = register_verified_game_id(
        db, _match(), _game(), source_scope="english_premier_league_default"
    )
    assert repeated["status"] == "already_registered"


def test_conflicting_id_for_same_match_is_rejected(tmp_path):
    db = tmp_path / "matchiq.sqlite3"
    _database(db)
    register_verified_game_id(
        db, _match(), _game(), source_scope="english_premier_league_default"
    )

    with pytest.raises(StrikerAPIIdentityError, match="autre identifiant"):
        register_verified_game_id(
            db, _match(), _game("striker-999"),
            source_scope="english_premier_league_default",
        )


def test_same_provider_id_cannot_be_attached_to_another_match(tmp_path):
    db = tmp_path / "matchiq.sqlite3"
    _database(db)
    conn = sqlite3.connect(db)
    conn.execute("""
        INSERT INTO matches (
            id, competition, home_team, away_team, kickoff,
            data_source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        "espn-eng.1-other", "Europe · Premier League", "Arsenal", "Chelsea",
        "2026-11-02T17:30:00+00:00", "espn", "2026-10-31T19:22:46+00:00",
    ))
    conn.execute("""
        INSERT INTO matchiq_match_sources (
            entity_type, match_id, source, source_label, external_id,
            source_scope, identifier_kind, registered_at, last_seen_at
        ) VALUES ('fixture', ?, 'strikerapi', 'StrikerAPI', ?, ?, 'provider_id', ?, ?)
    """, (
        "espn-eng.1-other", "striker-401", "english_premier_league_default",
        "2026-11-01T00:00:00+00:00", "2026-11-01T00:00:00+00:00",
    ))
    conn.commit()
    conn.close()

    with pytest.raises(StrikerAPIIdentityError, match="autre match"):
        register_verified_game_id(
            db, _match(), _game(),
            source_scope="english_premier_league_default",
        )


def test_scope_change_blocks_registered_id_reuse(tmp_path):
    db = tmp_path / "matchiq.sqlite3"
    _database(db)
    register_verified_game_id(
        db, _match(), _game(), source_scope="english_premier_league_default"
    )

    with pytest.raises(StrikerAPIIdentityError, match="périmètre"):
        find_registered_game_id(
            db, _match(), source_scope="bundesliga"
        )


def test_non_default_competition_scope_is_not_persisted_yet(tmp_path):
    db = tmp_path / "matchiq.sqlite3"
    _database(db)
    match = _match()
    match["competition"] = "Germany · Bundesliga"
    game = _game()

    result = register_verified_game_id(
        db, match, game, source_scope="bundesliga"
    )
    assert result is None
    conn = sqlite3.connect(db)
    count = conn.execute("SELECT COUNT(*) FROM matchiq_match_sources").fetchone()[0]
    conn.close()
    assert count == 0


def test_provider_team_mismatch_cannot_be_registered(tmp_path):
    db = tmp_path / "matchiq.sqlite3"
    _database(db)
    with pytest.raises(StrikerAPIIdentityError, match="équipes"):
        register_verified_game_id(
            db, _match(), _game(home="Arsenal"),
            source_scope="english_premier_league_default",
        )


def test_automation_reuses_registered_id_without_list_games():
    calls = []
    match = _match()

    def fake_call(tool, params):
        calls.append((tool, dict(params)))
        if tool == "get_odds":
            return {"games": [_game(params["game_id"])]}, {}, False, "2026-11-01T21:00:00+00:00"
        raise AssertionError(f"Unexpected provider call: {tool}")

    result = automatic_enrich_match(
        match,
        fake_call,
        configured=True,
        now=datetime(2026, 11, 1, 21, 0, tzinfo=timezone.utc),
        lookup_game_id=lambda _match, _scope: "striker-401",
        register_game_id=lambda *_args: pytest.fail("ID should already exist"),
    )

    assert [tool for tool, _params in calls] == ["get_odds"]
    assert result["status"] == "odds_fetched"
    assert result["identifier_reused"] is True
    assert result["game_id"] == "striker-401"


def test_automation_rejects_odds_response_for_wrong_fixture():
    calls = []

    def fake_call(tool, params):
        calls.append(tool)
        return {"games": [_game(params["game_id"], home="Arsenal")]}, {}, False, "2026-11-01T21:00:00+00:00"

    result = automatic_enrich_match(
        _match(),
        fake_call,
        configured=True,
        now=datetime(2026, 11, 1, 21, 0, tzinfo=timezone.utc),
        lookup_game_id=lambda _match, _scope: "striker-401",
    )

    assert calls == ["get_odds"]
    assert result["status"] == "registered_identifier_mismatch"
    assert result.get("best_bookmaker_odds") is None


def test_automation_registers_first_verified_lookup_before_odds():
    calls = []
    registrations = []

    def fake_call(tool, params):
        calls.append((tool, dict(params)))
        if tool == "list_games":
            return {"games": [_game()]}, {}, False, "2026-11-01T21:00:00+00:00"
        if tool == "get_odds":
            return {"games": [_game(params["game_id"])]}, {}, False, "2026-11-01T21:01:00+00:00"
        raise AssertionError(f"Unexpected provider call: {tool}")

    def register(selected_match, source_game, scope):
        registrations.append((selected_match["id"], source_game["game_id"], scope))
        return {"status": "registered"}

    result = automatic_enrich_match(
        _match(),
        fake_call,
        configured=True,
        now=datetime(2026, 11, 1, 21, 0, tzinfo=timezone.utc),
        lookup_game_id=lambda *_args: None,
        register_game_id=register,
    )

    assert [tool for tool, _params in calls] == ["list_games", "get_odds"]
    assert registrations == [(
        _match()["id"], "striker-401", "english_premier_league_default"
    )]
    assert result["identifier_registered"] is True
    assert result["status"] == "odds_fetched"
