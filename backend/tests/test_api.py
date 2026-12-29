from collections.abc import Callable
from threading import Event
from uuid import UUID, uuid4

import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import OperationalError

from app import main
from app.core.config import Settings
from app.services import readiness

CHECKS = {"postgres": "up", "redis": "up", "storage": "up"}
SECRET = "private-dependency-credential"


def ok(*args: object) -> None:
    return None


def failure(error: Exception) -> Callable[..., None]:
    def fail(*args: object) -> None:
        raise error

    return fail


@pytest.fixture
def app(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(main, "check_database", ok)
    monkeypatch.setattr(main.Redis, "ping", ok)
    monkeypatch.setattr(main.S3Storage, "check_bucket", ok)
    return main.create_app(settings)


def test_application_metadata_and_openapi(app: FastAPI) -> None:
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 200
        response = client.get("/openapi.json")
        assert response.status_code == 200
        spec = response.json()
        assert spec["info"]["title"] == "Verity"
        assert {"/api/v1/health/live", "/api/v1/health/ready", "/api/v1/me"} <= set(spec["paths"])
        assert "503" in spec["paths"]["/api/v1/health/ready"]["get"]["responses"]


def test_liveness_works_without_dependencies(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_probe(*args: object) -> None:
        pytest.fail("Liveness attempted to connect to infrastructure")

    monkeypatch.setattr(main, "check_database", unexpected_probe)
    monkeypatch.setattr(main.Redis, "ping", unexpected_probe)
    monkeypatch.setattr(main.S3Storage, "check_bucket", unexpected_probe)
    with TestClient(app) as client:
        response = client.get("/api/v1/health/live", headers={"X-Request-ID": "invalid"})
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert UUID(response.headers["X-Request-ID"]).version == 4


def test_readiness_success(app: FastAPI) -> None:
    request_id = str(uuid4())
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready", headers={"X-Request-ID": request_id})
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": CHECKS}
    assert response.headers["X-Request-ID"] == request_id


@pytest.mark.parametrize(
    ("name", "target", "attribute", "error"),
    [
        (
            "postgres",
            main,
            "check_database",
            OperationalError("SELECT 1", {}, RuntimeError(SECRET)),
        ),
        ("redis", main.Redis, "ping", RedisConnectionError(SECRET)),
        (
            "storage",
            main.S3Storage,
            "check_bucket",
            ClientError({"Error": {"Code": "403", "Message": SECRET}}, "HeadBucket"),
        ),
    ],
)
def test_readiness_failure_redacts_dependency_details(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    target: object,
    attribute: str,
    error: Exception,
) -> None:
    monkeypatch.setattr(target, attribute, failure(error))
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "checks": {**CHECKS, name: "down"}}
    assert SECRET not in response.text
    logs = capsys.readouterr().err
    assert SECRET not in logs
    assert "Dependency check failed" in logs


def test_readiness_deadline_and_probe_reuse(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    finish = Event()
    calls: list[int] = []

    def slow_probe(*args: object) -> None:
        calls.append(1)
        finish.wait(timeout=3)

    monkeypatch.setattr(main, "check_database", slow_probe)
    monkeypatch.setattr(readiness, "READINESS_DEADLINE_SECONDS", 0.2)

    with TestClient(app) as client:
        try:
            for _ in range(2):
                response = client.get("/api/v1/health/ready")
                assert response.status_code == 503
                assert response.json()["checks"] == {**CHECKS, "postgres": "down"}
            assert calls == [1]
        finally:
            finish.set()


def test_http_errors_use_the_correlation_id(app: FastAPI) -> None:
    with TestClient(app) as client:
        response = client.get("/missing")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "http_404",
            "message": "Not Found",
            "request_id": response.headers["X-Request-ID"],
        }
    }


def test_unexpected_error_redacts_details(app: FastAPI, capsys: pytest.CaptureFixture[str]) -> None:
    @app.get("/failing")
    async def failing() -> None:
        raise RuntimeError(SECRET)

    with TestClient(app) as client:
        response = client.get("/failing")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "http_500"
    assert SECRET not in response.text
    assert SECRET not in capsys.readouterr().err


def test_validation_error_redacts_invalid_input(app: FastAPI) -> None:
    @app.get("/validate")
    async def validate(value: int) -> int:
        return value

    with TestClient(app) as client:
        response = client.get("/validate", params={"value": SECRET})
    assert response.status_code == 422
    assert response.json()["error"] == {
        "code": "http_422",
        "message": "Request validation failed",
        "request_id": response.headers["X-Request-ID"],
    }
    assert SECRET not in response.text


def test_cors_respects_allowed_origins(settings: Settings) -> None:
    app = main.create_app(settings.model_copy(update={"cors_allowed_origins": []}))
    with TestClient(app) as client:
        rejected = client.get("/api/v1/health/live", headers={"Origin": "https://other.example"})
    assert "access-control-allow-origin" not in rejected.headers

    allowed = main.create_app(Settings(_env_file=None, cors_allowed_origins=["https://ui.example"]))
    with TestClient(allowed) as client:
        preflight = client.options(
            "/api/v1/health/live",
            headers={
                "Origin": "https://ui.example",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Request-ID",
            },
        )
    assert preflight.status_code == 200
    assert preflight.headers["Access-Control-Allow-Origin"] == "https://ui.example"
    assert UUID(preflight.headers["X-Request-ID"]).version == 4
