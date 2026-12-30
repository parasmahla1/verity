import pytest

from app.core.config import Settings

REQUIRED_ENV = {
    "DATABASE_URL": "postgresql+psycopg://test:test@db.invalid/verity",
    "REDIS_URL": "redis://redis.invalid/0",
    "CELERY_BROKER_URL": "redis://redis.invalid/1",
    "S3_BUCKET": "verity-test",
}


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
        monkeypatch.delenv(field.lower(), raising=False)


@pytest.fixture
def settings(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name, value in REQUIRED_ENV.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None, app_env="test", embedding_enabled=False)
