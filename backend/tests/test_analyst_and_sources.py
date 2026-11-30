from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app import main
from backend.app.main import create_app
from backend.app.providers import _normalize_match, is_recommended_league


def _future_kickoff(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds").replace("+00:00", "Z")


def test_openligadb_catalog_is_returned_from_provider(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "fetch_openligadb_available_leagues", lambda season: [
        {"league_shortcut": "fr1", "league_name": "Ligue 1", "season": season, "league_id": 10, "recommended": True}
    ])
    client = TestClient(create_app(tmp_path / "catalog.sqlite3"))
    response = client.get("/api/sources/openligadb/leagues?season=2026")
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["items"][0]["league_shortcut"] == "fr1"
    assert "cotes de bookmaker" in payload["note"]


def test_bulk_import_adds_upcoming_matches_without_odds(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "fetch_openligadb_available_leagues", lambda season: [
        {"league_shortcut": "fr1", "league_name": "Ligue 1", "season": season, "recommended": True}
    ])
    monkeypatch.setattr(main, "fetch_openligadb_season_matches", lambda shortcut, season: [
        {"id": "openligadb-900001", "competition": "Ligue 1", "home_team": "Équipe A", "away_team": "Équipe B",
         "kickoff": _future_kickoff(2), "home_score": None, "away_score": None,
         "data_source": "openligadb", "updated_at": datetime.now(timezone.utc).isoformat()},
        {"id": "openligadb-900002", "competition": "Ligue 1", "home_team": "Passé", "away_team": "Match",
         "kickoff": _future_kickoff(-2), "home_score": 1, "away_score": 0,
         "data_source": "openligadb", "updated_at": datetime.now(timezone.utc).isoformat()},
        {"id": "openligadb-900003", "competition": "Ligue 1", "home_team": "Trop loin", "away_team": "Match",
         "kickoff": _future_kickoff(220), "home_score": None, "away_score": None,
         "data_source": "openligadb", "updated_at": datetime.now(timezone.utc).isoformat()},
    ])
    client = TestClient(create_app(tmp_path / "bulk.sqlite3"))
    body = {"season": 2026, "league_shortcuts": ["fr1"], "days_ahead": 60}

    response = client.post("/api/sources/openligadb/import-upcoming", json=body)
    assert response.status_code == 200
    payload = response.json()
    assert payload["matches_found"] == 1
    assert payload["real_odds_available"] is False
    assert payload["player_statistics_available"] is False

    matches = client.get("/api/matches?data_source=openligadb").json()
    assert matches["count"] == 1
    assert matches["items"][0]["home_team"] == "Équipe A"

    # Repeating the import updates by provider ID instead of duplicating rows.
    response2 = client.post("/api/sources/openligadb/import-upcoming", json=body)
    assert response2.status_code == 200
    assert client.get("/api/matches?data_source=openligadb").json()["count"] == 1


def test_bulk_import_rejects_competition_not_in_provider_catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "fetch_openligadb_available_leagues", lambda season: [
        {"league_shortcut": "fr1", "league_name": "Ligue 1", "season": season, "recommended": True}
    ])
    client = TestClient(create_app(tmp_path / "invalid-league.sqlite3"))
    response = client.post("/api/sources/openligadb/import-upcoming", json={
        "season": 2026, "league_shortcuts": ["not-a-real-league"], "days_ahead": 60,
    })
    assert response.status_code == 422
    assert "invalid_shortcuts" in response.json()["detail"]


def test_provider_match_normalization_does_not_invent_fields():
    normalized = _normalize_match({
        "matchID": 123,
        "leagueName": "Ligue test",
        "matchDateTimeUTC": _future_kickoff(1),
        "team1": {"teamName": "À domicile"},
        "team2": {"teamName": "À l'extérieur"},
        "matchResults": [],
    }, shortcut="fr1", season=2026)
    assert normalized is not None
    assert normalized["id"] == "openligadb-123"
    assert normalized["home_score"] is None
    assert normalized["away_score"] is None
    assert normalized["data_source"] == "openligadb"
    assert "odds" not in normalized
    assert "player_statistics" not in normalized


def test_major_league_recommendation_is_only_a_catalog_hint():
    assert is_recommended_league("fr1", "Ligue 1") is True
    assert is_recommended_league("unknown", "Compétition régionale") is False


def _seed_demo_match_for_test(client):
    """Une démo est créée uniquement dans le test qui vérifie ses limites."""
    import sqlite3

    with sqlite3.connect(str(client.app.state.db_path)) as conn:
        conn.execute(
            """INSERT OR REPLACE INTO matches
               (id, competition, home_team, away_team, kickoff,
                home_score, away_score, data_source)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "demo-001", "Ligue de démonstration",
                "Paris FC", "Lyon", "2026-10-26T20:00:00",
                None, None, "demo",
            ),
        )


def test_analyst_report_explains_demo_and_manual_model_limits(tmp_path):
    client = TestClient(create_app(tmp_path / "report.sqlite3"))
    _seed_demo_match_for_test(client)
    response = client.post("/api/analysis/report", json={
        "match_id": "demo-001", "depth": "maximum", "behavior": "rank",
        "home_lambda": 1.4, "away_lambda": 1.1,
    })
    assert response.status_code == 200
    report = response.json()
    assert report["source_label"] == "Données fictives de démonstration"
    assert report["real_odds_available"] is False
    assert report["player_statistics_available"] is False
    assert "non validée" in report["report_text"].lower()
    assert "impossible" in report["report_text"].lower()


def test_chat_uses_explicit_fallback_when_local_llm_fails(monkeypatch, tmp_path):
    def fail_ollama(*args, **kwargs):
        raise RuntimeError("Ollama absent pour test")

    monkeypatch.setattr(main, "ask_ollama", fail_ollama)
    client = TestClient(create_app(tmp_path / "chat.sqlite3"))
    _seed_demo_match_for_test(client)
    response = client.post("/api/analyst/chat", json={
        "match_id": "demo-001", "message": "Quelles sont les cotes et les value bets ?",
        "depth": "expert", "behavior": "rank", "history": [], "mode": "llm",
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "deterministic_fallback"
    assert payload["requested_mode"] == "llm"
    assert payload["validation"]["status"] == "rejected"
    assert "aucune cote bookmaker réelle" in payload["answer"].lower()


def test_chat_is_deterministic_by_default_without_calling_llm(monkeypatch, tmp_path):
    called = {"llm": False}

    def unexpected_ollama(*args, **kwargs):
        called["llm"] = True
        return "Réponse LLM"

    monkeypatch.setattr(main, "ask_ollama", unexpected_ollama)
    client = TestClient(create_app(tmp_path / "chat-default.sqlite3"))
    _seed_demo_match_for_test(client)
    response = client.post("/api/analyst/chat", json={
        "match_id": "demo-001", "message": "Analyse ce match",
        "depth": "expert", "behavior": "explain", "history": [],
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "deterministic"
    assert payload["validation"]["status"] == "not_run"
    assert called["llm"] is False


def test_missing_match_report_returns_404(tmp_path):
    client = TestClient(create_app(tmp_path / "missing.sqlite3"))
    response = client.post("/api/analysis/report", json={"match_id": "unknown-match"})
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Parcours complet Analyste IA : génération inventée -> rejet -> repli.
# Aucun service externe n'est appelé : `ask_ollama` est simulé.
# ---------------------------------------------------------------------------
def _chat(client, message="Analyse ce match"):
    return client.post("/api/analyst/chat", json={
        "match_id": "demo-001", "message": message, "depth": "expert",
        "behavior": "explain", "history": [], "mode": "llm",
    })


def test_chat_rejects_invented_availability_and_never_publishes_it(monkeypatch, tmp_path):
    invented = "Le gardien titulaire est blessé et sera absent pour ce match."
    monkeypatch.setattr(main, "ask_ollama", lambda *a, **k: invented)
    client = TestClient(create_app(tmp_path / "reject-injury.sqlite3"))
    _seed_demo_match_for_test(client)

    response = _chat(client)
    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "deterministic_fallback"
    assert payload["requested_mode"] == "llm"
    assert payload["validation"]["status"] == "rejected"
    assert "disponibilité inventée" in payload["validation"]["violation"]
    # La réponse rejetée est tracée par empreinte mais jamais publiée.
    assert payload["validation"]["rejected_response_sha256"]
    assert payload["validation"]["rejected_response_chars"] == len(invented)
    assert invented not in payload["answer"]
    assert "blessé" not in payload["answer"].lower()


def test_chat_rejects_truncated_answer_and_falls_back(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "ask_ollama", lambda *a, **k: "Le match oppose deux equipes solides sans")
    client = TestClient(create_app(tmp_path / "reject-truncated.sqlite3"))
    _seed_demo_match_for_test(client)
    payload = _chat(client).json()
    assert payload["mode"] == "deterministic_fallback"
    assert payload["validation"]["status"] == "rejected"
    assert "tronquée" in payload["validation"]["violation"]


def test_chat_accepts_traceable_llm_answer(monkeypatch, tmp_path):
    compliant = "Le coup d'envoi est fixé au 2026-10-26. Les probabilités ne sont pas calibrées."
    monkeypatch.setattr(main, "ask_ollama", lambda *a, **k: compliant)
    client = TestClient(create_app(tmp_path / "accept.sqlite3"))
    _seed_demo_match_for_test(client)
    payload = _chat(client).json()
    assert payload["mode"] == "ollama_local"
    assert payload["validation"]["status"] == "passed"
    assert payload["answer"] == compliant
    assert "rejected_response_sha256" not in payload["validation"]


def test_chat_rejection_is_traced_in_timings_and_factuality(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "ask_ollama", lambda *a, **k: "Il y a eu 12 corners dans ce match.")
    client = TestClient(create_app(tmp_path / "trace.sqlite3"))
    _seed_demo_match_for_test(client)
    payload = _chat(client).json()
    assert payload["mode"] == "deterministic_fallback"
    timings = payload["timings_ms"]
    assert timings["report_build"] >= 0
    assert timings["validation"] >= 0
    assert timings["fallback"] >= 0
    assert timings["request_total"] >= timings["generation_total"]
    # L'enveloppe de factualité reste présente même après rejet.
    assert payload["factuality"]
