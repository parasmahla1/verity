from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_settings_require_infrastructure(clean_env: None) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)

    assert {issue["loc"] for issue in exc.value.errors()} == {
        ("database_url",),
        ("redis_url",),
        ("celery_broker_url",),
        ("s3_bucket",),
    }


def test_env_variables_override_file(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = tmp_path / ".env"
    env.write_text(
        'APP_NAME="Verity File"\nCORS_ALLOWED_ORIGINS=["http://localhost:3000"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("APP_NAME", "Verity Override")
    monkeypatch.setenv("CELERY_CONCURRENCY", "3")

    resolved = Settings(_env_file=env)
    assert resolved.app_name == "Verity Override"
    assert resolved.celery_concurrency == 3
    assert [str(origin) for origin in resolved.cors_allowed_origins] == ["http://localhost:3000/"]
    assert resolved.s3_endpoint_url is None
    assert resolved.celery_result_backend is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"database_url": "postgresql://localhost/verity"}, "postgresql+psycopg"),
        ({"cors_allowed_origins": ["http://localhost/path"]}, "HTTP origins"),
        ({"s3_access_key_id": "test-access"}, "both S3 credential settings"),
        ({"celery_task_soft_time_limit": 30}, "below the hard time limit"),
        ({"s3_bucket": "Invalid_Bucket"}, "String should match pattern"),
    ],
)
def test_invalid_configuration(
    settings: Settings, overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None, **overrides)

    assert message in str(exc.value)
    assert "test-access" not in str(exc.value)


def test_s3_secrets_are_redacted(settings: Settings) -> None:
    resolved = Settings(
        _env_file=None, s3_access_key_id="test-access", s3_secret_access_key="test-secret"
    )
    assert "test-secret" not in resolved.model_dump_json()
    assert "test-access" not in repr(resolved)
