from fastapi.testclient import TestClient

from app import __version__
from app.core.config import Settings
from app.main import create_app


def make_client(**overrides: object) -> TestClient:
    settings = Settings(_env_file=None, **overrides)  # type: ignore[arg-type]
    return TestClient(create_app(settings))


def test_health_returns_ok() -> None:
    response = make_client(environment="test").get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "nexoro-api", "version": __version__}


def test_cors_allows_configured_origin_only() -> None:
    client = make_client(environment="test", cors_origins=["http://localhost:3000"])

    allowed = client.get("/health", headers={"Origin": "http://localhost:3000"})
    blocked = client.get("/health", headers={"Origin": "https://evil.example"})

    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert "access-control-allow-origin" not in blocked.headers


def test_api_docs_disabled_in_production() -> None:
    client = make_client(environment="production", cors_origins=["https://app.nexoro.example"])

    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/health").status_code == 200
