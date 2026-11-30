"""Tests des connecteurs de collecte : parsing, provenance, quotas, refus.

Aucun test ne frappe une API réelle : les fixtures viennent de réponses
enregistrées, et le client HTTP est remplacé par un faux transport.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path

import pytest

from backend.app.sources import store
from backend.app.sources.adapters import au_odds, football_charts, openligadb, sportscore, touchlinewire
from backend.app.sources.client import SourceClient

FIXTURES = Path(__file__).parent / "fixtures" / "sources"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture()
def conn(tmp_path):
    database = store.connect(tmp_path / "sources.sqlite3")
    store.register_default_sources(database)
    yield database
    database.close()


# --------------------------------------------------------------- OpenLigaDB
def test_openligadb_parses_finished_match_and_goals():
    item = fixture("openligadb_match.json")
    row = openligadb.parse_match(item)
    assert row["external_id"] == str(item["matchID"])
    assert row["competition_external"] == "bl1"
    assert row["season"] == "2026"
    assert row["status"] == "finished"
    assert row["home_goals"] is not None and row["away_goals"] is not None
    assert row["kickoff_utc"].endswith("Z")
    events = openligadb.parse_events(item)
    assert len(events) == len(item.get("goals") or []) == 6
    assert all(e["minute"] is not None for e in events)
    assert {e["event_type"] for e in events} <= {"goal", "penalty", "own_goal"}


def test_openligadb_unfinished_match_has_no_score():
    item = fixture("openligadb_match.json")
    item = dict(item, matchIsFinished=False)
    row = openligadb.parse_match(item)
    assert row["home_goals"] is None and row["away_goals"] is None
    assert row["status"] == "scheduled"
    assert row["data_status"] == "not_available"


def test_openligadb_missing_halftime_stays_null():
    item = dict(fixture("openligadb_match.json"), matchResults=[])
    row = openligadb.parse_match(item)
    assert row["home_ht"] is None and row["away_ht"] is None


# -------------------------------------------------------- Football Charts
def test_football_charts_row_parsing_and_stable_id():
    text = (FIXTURES / "football_charts_sample.csv").read_text(encoding="utf-8")
    rows = list(csv.DictReader(io.StringIO(text)))
    parsed = [football_charts.parse_row(r) for r in rows]
    assert len(parsed) == 2
    first = parsed[0]
    assert first["competition_external"] == "algir1"
    assert first["season"] == "2023-2024"
    assert first["kickoff_utc"] == "2023-09-15T15:00:00Z"
    assert (first["home_goals"], first["away_goals"]) == (1, 0)
    assert first["published_at"] == football_charts.PUBLICATION_DATE
    assert football_charts.parse_row(rows[0])["external_id"] == first["external_id"]
    events = football_charts.parse_goals(rows[0])
    assert [e["minute"] for e in events] == [61]
    assert events[0]["team"] is None and events[0]["player"] is None


def test_football_charts_without_goal_times_creates_no_event():
    row = {"league": "x", "league_name": "X", "country": "Y", "season": "2024",
           "match_date": "2024-05-01", "time": "", "kickoff_utc": "",
           "home_team": "A", "away_team": "B", "ht_result": "0:0", "ft_result": "0:0",
           "home_goals": "0", "away_goals": "0", "total_goals": "0", "result": "D",
           "first_goal_time": "", "all_goal_times": ""}
    assert football_charts.parse_goals(row) == []
    parsed = football_charts.parse_row(row)
    assert parsed["kickoff_utc"] == "2024-05-01T00:00:00Z"  # heure inconnue → minuit UTC, pas d'invention de fuseau
    assert parsed["home_ht"] == 0 and parsed["away_ht"] == 0


# ---------------------------------------------------------------- AU Odds
def test_au_odds_quote_parsing_keeps_provenance_fields():
    quote = au_odds.parse_quote(fixture("au_odds_quote.json"))
    assert quote["event_external"] == "live_test123"
    assert quote["bookmaker"] == "sportsbet"
    assert quote["market"] == "h2h"
    assert quote["decimal_odds"] == 2.10
    assert quote["captured_at"] == "2026-11-30T04:00:00+00:00"
    assert quote["freshness_seconds"] == 120
    assert quote["home_team"] == "Arsenal"


def test_au_odds_rejects_invalid_price():
    quote = fixture("au_odds_quote.json")
    assert au_odds.parse_quote(dict(quote, decimal_odds=1.0)) is None
    assert au_odds.parse_quote(dict(quote, decimal_odds="n/a")) is None


# --------------------------------------------------------------- SportScore
def test_sportscore_match_status_mapping_and_slug():
    item = fixture("sportscore_match.json")
    row = sportscore.parse_match(item)
    assert row["external_id"] == "sv-dakota-vs-bubali-sc"
    assert row["competition_external"] == "aruba-division-di-honor"
    assert row["status"] == "finished"
    assert row["home_goals"] == 2 and row["away_goals"] == 4
    live = sportscore.parse_match(dict(item, status="live", home_score="1", away_score="0"))
    assert live["status"] == "live"
    assert live["home_goals"] is None  # un score live n'est pas un résultat final


def test_sportscore_standings_parser_reads_tables_structure(conn, monkeypatch):
    payload = {"competition": "Test League", "season": "2026/27",
               "tables": [{"group": "", "rows": [
                   {"pos": 1, "team": "Real Madrid", "team_slug": "real-madrid", "p": 5,
                    "w": 5, "d": 0, "l": 0, "gf": 18, "ga": 8, "gd": 10, "pts": 15,
                    "form": "WWWWW"}]}]}
    client = SourceClient("sportscore", sportscore.BASE_URL, conn)
    monkeypatch.setattr(client, "get_json", lambda *a, **k: (payload, {"cached": False}))
    result = sportscore.collect_standings(conn, client, slug="test-league")
    assert result["rows"] == 1
    row = conn.execute("SELECT * FROM source_standings WHERE competition_external='test-league'").fetchone()
    assert row["team_name"] == "Real Madrid" and row["points"] == 15 and row["rank"] == 1


# ---------------------------------------------------------- Touchline Wire
def test_touchlinewire_lineup_is_predicted_not_official():
    club = fixture("touchlinewire_lineup.json")
    slug, formation, players = touchlinewire.parse_lineup(club)
    assert slug == "arsenal"
    assert formation
    assert any(p["is_starter"] == 1 for p in players)
    assert any(p["is_starter"] == 0 for p in players)
    assert all(p["player_external"] is not None for p in players)


def test_touchlinewire_lineup_rows_never_flagged_official(conn, monkeypatch):
    club = fixture("touchlinewire_lineup.json")
    payload = {"meta": {"timestamp_iso": "2026-11-30T00:00:00Z"}, "data": [club]}
    client = SourceClient("touchlinewire", touchlinewire.BASE_URL, conn)
    monkeypatch.setattr(client, "get_json",
                        lambda path, *a, **k: (payload if "lineups" in path else
                                               ({"data": [], "meta": {}} if "table" in path else {"data": [], "meta": {}}),
                                               {"cached": False}))
    touchlinewire.collect(conn, client)
    rows = conn.execute("SELECT is_predicted, is_official FROM source_lineups").fetchall()
    assert rows and all(r["is_predicted"] == 1 and r["is_official"] == 0 for r in rows)


def test_touchlinewire_injury_keeps_chance_of_playing():
    injury = touchlinewire.parse_injury(fixture("touchlinewire_injury.json"))
    assert injury["player_external"] is not None
    assert injury["status"]
    assert "chance_of_playing" in injury


# ------------------------------------------------------------------ Store
def test_store_is_separate_from_main_database():
    assert Path(store.DEFAULT_SOURCE_DB) != Path("backend/matchiq.sqlite3")
    assert "matchiq_sources" in str(store.DEFAULT_SOURCE_DB)


def test_upsert_match_is_idempotent_and_tracks_hash(conn):
    row = openligadb.parse_match(fixture("openligadb_match.json"))
    assert store.upsert_match(conn, "openligadb", row) is True
    assert store.upsert_match(conn, "openligadb", row) is False
    count = conn.execute("SELECT COUNT(*) FROM source_matches").fetchone()[0]
    assert count == 1
    changed = dict(row, home_goals=9)
    assert store.upsert_match(conn, "openligadb", changed) is True
    stored = conn.execute("SELECT home_goals, payload_hash FROM source_matches").fetchone()
    assert stored["home_goals"] == 9


def test_events_are_replaced_not_duplicated(conn):
    item = fixture("openligadb_match.json")
    match_id = str(item["matchID"])
    store.upsert_match(conn, "openligadb", openligadb.parse_match(item))
    store.replace_events(conn, "openligadb", match_id, openligadb.parse_events(item))
    store.replace_events(conn, "openligadb", match_id, openligadb.parse_events(item))
    count = conn.execute("SELECT COUNT(*) FROM source_match_events WHERE external_id=?",
                         (match_id,)).fetchone()[0]
    assert count == 6


def test_budget_is_checked_before_network(conn):
    conn.execute("UPDATE source_registry SET daily_quota=1, min_interval_seconds=0 WHERE source_id='au_odds'")
    conn.execute("INSERT INTO source_runs(run_id, source_id, endpoint, started_at, status, requests)"
                 " VALUES ('r1','au_odds','/v1/latest',?, 'ok', 1)",
                 (store.now_iso(),))
    conn.commit()
    client = SourceClient("au_odds", au_odds.BASE_URL, conn)
    assert client.remaining() == 0
    with pytest.raises(store.QuotaExceeded):
        client.get_json("/v1/latest", {"limit": 1})


def test_blocked_response_is_not_bypassed(conn, monkeypatch):
    class FakeResponse:
        status_code = 429
        text = '{"error":"quota"}'
        content = b'{"error":"quota"}'
        headers = {"Retry-After": "3600"}

        def json(self):
            return {"error": "quota"}

    calls = []

    def fake_get(*args, **kwargs):
        calls.append(args[0] if args else kwargs.get("url"))
        return FakeResponse()

    monkeypatch.setattr("backend.app.sources.client.httpx.get", fake_get)
    client = SourceClient("au_odds", au_odds.BASE_URL, conn)
    with pytest.raises(store.SourceBlocked):
        client.get_json("/v1/latest", {"limit": 1})
    assert len(calls) == 1, "un 429 ne doit déclencher aucune nouvelle tentative"
    raw = conn.execute("SELECT http_status FROM source_raw_payloads").fetchall()
    assert raw and raw[0]["http_status"] == 429


def test_successful_response_is_archived_with_sha(conn, monkeypatch):
    class FakeResponse:
        status_code = 200
        text = '{"quotes": []}'
        content = b'{"quotes": []}'
        headers = {}

        def json(self):
            return {"quotes": []}

    monkeypatch.setattr("backend.app.sources.client.httpx.get", lambda *a, **k: FakeResponse())
    client = SourceClient("au_odds", au_odds.BASE_URL, conn)
    payload, meta = client.get_json("/v1/latest", {"limit": 1})
    assert payload == {"quotes": []}
    assert meta["cached"] is False
    archived = conn.execute("SELECT sha256, bytes, body FROM source_raw_payloads").fetchone()
    assert len(archived["sha256"]) == 64 and archived["bytes"] == len(FakeResponse.content)


def test_coverage_reports_real_counts_only(conn):
    store.upsert_match(conn, "openligadb", openligadb.parse_match(fixture("openligadb_match.json")))
    rows = {r["source_id"]: r for r in store.coverage(conn)}
    assert rows["openligadb"]["matches"] == 1
    assert rows["openligadb"]["matches_with_score"] == 1
    assert rows["football_charts"]["matches"] == 0
    assert rows["openfootapi"]["enabled"] is False


def test_data_status_vocabulary_is_explicit():
    assert set(store.DATA_STATUSES) == {
        "available", "not_available", "not_covered", "not_collected", "stale",
        "estimated", "predicted", "official",
    }


def test_source_runs_record_failures(conn):
    with pytest.raises(RuntimeError):
        with store.run(conn, "au_odds", "/v1/latest"):
            raise RuntimeError("panne simulée")
    row = conn.execute("SELECT status, error FROM source_runs").fetchone()
    assert row["status"] == "failed"
    assert "panne simulée" in row["error"]
