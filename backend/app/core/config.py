from pathlib import Path
from typing import Literal, Self

from pydantic import (
    AnyHttpUrl,
    Field,
    PostgresDsn,
    RedisDsn,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_name: str = Field(default="Verity", min_length=1)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    cors_allowed_origins: list[AnyHttpUrl] = Field(default_factory=list)

    database_url: PostgresDsn
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=5, ge=0)
    redis_url: RedisDsn

    celery_broker_url: RedisDsn
    celery_result_backend: RedisDsn | None = None
    celery_concurrency: int = Field(default=2, ge=1)
    celery_task_soft_time_limit: int = Field(default=25, ge=1)
    celery_task_time_limit: int = Field(default=30, ge=2)

    s3_endpoint_url: AnyHttpUrl | None = None
    s3_region: str = Field(default="us-east-1", min_length=1)
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_bucket: str = Field(min_length=3, max_length=63, pattern=r"^[a-z0-9][a-z0-9-]+[a-z0-9]$")

    @field_validator("database_url")
    @classmethod
    def use_psycopg(cls, value: PostgresDsn) -> PostgresDsn:
        if value.scheme != "postgresql+psycopg" or len(value.hosts()) != 1:
            raise ValueError("Use a single-host postgresql+psycopg URL")
        return value

    @field_validator("cors_allowed_origins")
    @classmethod
    def validate_origins(cls, origins: list[AnyHttpUrl]) -> list[AnyHttpUrl]:
        for origin in origins:
            if (
                origin.path != "/"
                or origin.query is not None
                or origin.fragment is not None
                or origin.username is not None
                or origin.password is not None
            ):
                raise ValueError("CORS entries must be HTTP origins")
        return origins

    @model_validator(mode="after")
    def validate_related_settings(self) -> Self:
        if bool(self.s3_access_key_id) != bool(self.s3_secret_access_key):
            raise ValueError("Provide both S3 credential settings or omit both")
        if self.celery_task_soft_time_limit >= self.celery_task_time_limit:
            raise ValueError("The Celery soft time limit must be below the hard time limit")
        return self
