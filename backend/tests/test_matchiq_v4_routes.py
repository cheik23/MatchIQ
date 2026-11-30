from fastapi.testclient import TestClient

from backend.app.main import create_app


def test_v4_routes_are_registered_and_return_measured_payloads(tmp_path):
    app = create_app(tmp_path / "v4-routes.sqlite3")
    client = TestClient(app)

    health = client.get("/api/v4/health")
    assert health.status_code == 200
    assert "counts" in health.json()

    stake = client.get(
        "/api/v4/risk/stake",
        params={"probability": 0.55, "odd": 2.1, "bankroll": 1000},
    )
    assert stake.status_code == 200
    assert stake.json()["execution"] == "manual_only"

    performance = client.get("/api/v4/model/performance", params={"source": "backtest"})
    assert performance.status_code == 200
    assert performance.json()["count"] == 0