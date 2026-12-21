from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_endpoint() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "ourworld-api"}


def test_world_bootstrap_is_non_sensitive() -> None:
    response = client.get("/api/v1/world")
    assert response.status_code == 200
    assert response.json()["name"] == "OurWorld"
