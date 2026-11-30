from fastapi.testclient import TestClient
from backend.app.main import create_app

def test_health_marks_no_live_connection(tmp_path):
    client = TestClient(create_app(tmp_path / "test.sqlite3"))
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["live_data_connected"] is False

def test_matches_start_without_demo_fixtures(tmp_path):
    client = TestClient(create_app(tmp_path / "empty.sqlite3"))
    response = client.get("/api/matches")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 0
    assert data["items"] == []
    assert data["data_mode"] == "empty"

def test_poisson_probabilities_sum_to_one(tmp_path):
    client = TestClient(create_app(tmp_path / "test.sqlite3"))
    response = client.post("/api/predictions", json={
        "home_lambda": 1.45, "away_lambda": 1.05, "max_goals": 8
    })
    assert response.status_code == 200
    data = response.json()
    assert abs(data["home_win"] + data["draw"] + data["away_win"] - 1) < 1e-9
    assert len(data["top_scores"]) == 8
    assert "non entraîné" in data["warning"]
    # Grille adaptative : la masse hors grille reste sous la tolérance annoncée.
    assert data["tail_mass_omitted"] < 1e-9
    assert data["distribution"]["status"] == "complete"


def test_poisson_truncation_is_reported(tmp_path):
    client = TestClient(create_app(tmp_path / "test.sqlite3"))
    response = client.post("/api/predictions", json={
        "home_lambda": 0.266574, "away_lambda": 4.69, "max_goals": 8
    })
    assert response.status_code == 200
    data = response.json()
    # λ=4,69 : une grille fixe à 8 buts omettrait près de 5 % de la masse.
    # La grille doit grandir pour que la distribution soit complète.
    assert data["distribution"]["max_goals"] >= 20
    assert data["tail_mass_omitted"] < 1e-9
    assert data["distribution"]["status"] == "complete"
    assert abs(data["home_win"] + data["draw"] + data["away_win"] - 1) < 1e-9
    assert abs(data["one_x_two_sum"] - 1) < 1e-9


def test_value_calculation(tmp_path):
    client = TestClient(create_app(tmp_path / "test.sqlite3"))
    response = client.post("/api/value", json={"probability": 0.55, "odds": 2.1})
    assert response.status_code == 200
    data = response.json()
    assert abs(data["implied_probability"] - 1 / 2.1) < 1e-9
    assert data["positive_theoretical_edge"] is True

def test_invalid_odds_rejected(tmp_path):
    client = TestClient(create_app(tmp_path / "test.sqlite3"))
    response = client.post("/api/value", json={"probability": 0.5, "odds": 1})
    assert response.status_code == 422
