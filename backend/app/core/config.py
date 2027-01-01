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
    verity_app_url: AnyHttpUrl = AnyHttpUrl("http://localhost:3000")
    clerk_issuer: AnyHttpUrl | None = None
    clerk_secret_key: SecretStr | None = None
    clerk_authorized_parties: list[AnyHttpUrl] = Field(default_factory=list)
    clerk_audience: str | None = None
    invitation_expiration_days: int = Field(default=7, ge=1, le=30)

    database_url: PostgresDsn
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=5, ge=0)
    redis_url: RedisDsn

    celery_broker_url: RedisDsn
    celery_result_backend: RedisDsn | None = None
    celery_concurrency: int = Field(default=1, ge=1)
    celery_task_soft_time_limit: int = Field(default=25, ge=1)
    celery_task_time_limit: int = Field(default=30, ge=2)

    s3_endpoint_url: AnyHttpUrl | None = None
    s3_region: str = Field(default="us-east-1", min_length=1)
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_bucket: str = Field(min_length=3, max_length=63, pattern=r"^[a-z0-9][a-z0-9-]+[a-z0-9]$")
    max_document_size_bytes: int = Field(default=25 * 1024 * 1024, ge=64, le=100 * 1024 * 1024)
    document_upload_chunk_size: int = Field(default=64 * 1024, ge=4096, le=1024 * 1024)
    document_upload_concurrency: int = Field(default=3, ge=1, le=16)
    storage_operation_timeout: float = Field(default=10, gt=0, le=120)
    document_recovery_min_age_seconds: int = Field(default=300, ge=1, le=86400)
    document_parser_provider: Literal["pymupdf", "docling"] = "pymupdf"
    docling_artifacts_path: Path | None = None
    document_max_pages: int = Field(default=100, ge=1, le=300)
    document_max_extracted_characters: int = Field(default=500_000, ge=1, le=3_000_000)
    document_max_elements: int = Field(default=5000, ge=1, le=30_000)
    document_parse_timeout_seconds: int = Field(default=60, ge=1, le=300)
    document_parse_memory_mib: int = Field(default=1024, ge=128, le=16384)
    ingestion_max_attempts: int = Field(default=3, ge=1, le=10)
    ingestion_retry_base_seconds: int = Field(default=10, ge=1, le=300)
    ingestion_task_soft_seconds: int = Field(default=100, ge=2, le=900)
    ingestion_task_hard_seconds: int = Field(default=120, ge=3, le=1000)
    ingestion_lease_seconds: int = Field(default=150, ge=4, le=3600)
    ingestion_dispatch_interval_seconds: int = Field(default=3, ge=1, le=60)

    chunk_target_tokens: int = Field(default=480, ge=8, le=2048)
    chunk_max_tokens: int = Field(default=480, ge=8, le=2048)
    chunk_overlap_tokens: int = Field(default=64, ge=0, le=512)
    chunk_include_heading_context: bool = False
    chunk_min_preferred_tokens: int = Field(default=64, ge=1, le=2048)
    chunk_max_count: int = Field(default=5000, ge=1, le=10000)
    chunk_max_input_characters: int = Field(default=500000, ge=1, le=3_000_000)
    chunk_process_timeout_seconds: int = Field(default=45, ge=2, le=300)
    chunk_max_attempts: int = Field(default=3, ge=1, le=10)
    chunk_retry_base_seconds: int = Field(default=10, ge=1, le=300)
    chunk_execution_lease_seconds: int = Field(default=90, ge=13, le=3600)

    embedding_enabled: bool = True
    embedding_batch_size: int = Field(default=16, ge=1, le=32)
    embedding_batch_tokens: int = Field(default=8192, ge=512, le=16384)
    embedding_max_chunks: int = Field(default=5000, ge=1, le=5000)
    embedding_timeout_seconds: int = Field(default=300, ge=5, le=900)
    embedding_lease_seconds: int = Field(default=360, ge=16, le=1800)
    embedding_max_attempts: int = Field(default=3, ge=1, le=10)
    embedding_retry_base_seconds: int = Field(default=10, ge=1, le=300)
    embedding_worker_concurrency: int = Field(default=1, ge=1, le=2)
    embedding_cpu_threads: int = Field(default=2, ge=1, le=8)
    embedding_chunk_tokens: int = Field(default=480, ge=65, le=512)

    retrieval_default_mode: Literal["exact", "approximate"] = "exact"
    retrieval_default_strategy: Literal["fixed", "structure"] = "fixed"
    retrieval_default_profile: Literal["semantic", "lexical", "hybrid", "hybrid_reranked"] = (
        "semantic"
    )
    retrieval_default_top_k: int = Field(default=8, ge=1, le=30)
    retrieval_max_top_k: int = Field(default=30, ge=1, le=30)
    retrieval_hnsw_ef_search: int = Field(default=80, ge=1, le=1000)
    retrieval_context_token_budget: int = Field(default=24000, ge=2048, le=96000)
    retrieval_max_question_length: int = Field(default=2000, ge=32, le=4000)
    retrieval_max_concurrent_queries: int = Field(default=2, ge=1, le=8)
    retrieval_embedding_timeout_seconds: int = Field(default=45, ge=1, le=90)
    retrieval_semantic_candidate_k: int = Field(default=30, ge=1, le=50)
    retrieval_lexical_candidate_k: int = Field(default=30, ge=1, le=50)
    retrieval_fusion_candidate_k: int = Field(default=20, ge=1, le=50)
    retrieval_rrf_k: int = Field(default=60, ge=1, le=1000)
    grounding_verification_mode: Literal["disabled", "strict"] = "disabled"
    grounding_allow_strict: bool = True
    grounding_max_claims: int = Field(default=6, ge=1, le=8)
    grounding_max_evidence_per_claim: int = Field(default=6, ge=2, le=12)
    grounding_max_concurrent_requests: int = Field(default=1, ge=1, le=4)
    nli_timeout_seconds: int = Field(default=60, ge=1, le=180)
    nli_batch_size: int = Field(default=4, ge=1, le=16)
    nli_max_windows_per_evidence: int = Field(default=3, ge=1, le=8)
    nli_max_total_pairs: int = Field(default=96, ge=2, le=256)
    nli_entailment_threshold: float = Field(default=0.95, ge=0.5, le=1)
    nli_contradiction_threshold: float = Field(default=0.90, ge=0.5, le=1)
    nli_entailment_margin: float = Field(default=0.50, ge=0, le=1)
    nli_contradiction_margin: float = Field(default=0.50, ge=0, le=1)
    reranker_batch_size: int = Field(default=4, ge=1, le=16)
    reranker_max_candidates: int = Field(default=30, ge=1, le=50)
    reranker_max_windows_per_candidate: int = Field(default=8, ge=1, le=32)
    reranker_max_total_pairs: int = Field(default=80, ge=1, le=256)
    reranker_timeout_seconds: int = Field(default=90, ge=1, le=240)
    reranker_max_concurrent_requests: int = Field(default=1, ge=1, le=4)
    gemini_api_key: SecretStr | None = None
    gemini_model: str = Field(default="gemini-3.5-flash-lite", pattern=r"^gemini-[a-z0-9.-]+$")
    llm_max_output_tokens: int = Field(default=768, ge=128, le=4096)
    llm_request_timeout_seconds: int = Field(default=35, ge=2, le=90)
    llm_max_retries: int = Field(default=1, ge=0, le=2)

    @field_validator("database_url")
    @classmethod
    def use_psycopg(cls, value: PostgresDsn) -> PostgresDsn:
        if value.scheme != "postgresql+psycopg" or len(value.hosts()) != 1:
            raise ValueError("Use a single-host postgresql+psycopg URL")
        return value

    @field_validator("cors_allowed_origins", "clerk_authorized_parties")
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
                raise ValueError("Entries must be HTTP origins")
        return origins

    @model_validator(mode="after")
    def validate_grounding(self):
        if not self.grounding_allow_strict and self.grounding_verification_mode == "strict":
            raise ValueError("The default verification mode must be enabled.")
        if self.nli_batch_size > self.nli_max_total_pairs:
            raise ValueError("The NLI batch size exceeds the total pair budget.")
        return self

    @model_validator(mode="after")
    def validate_related_settings(self) -> Self:
        self.validate_origins([self.verity_app_url])
        if self.clerk_issuer:
            self.validate_origins([self.clerk_issuer])
            if self.clerk_issuer.scheme != "https":
                raise ValueError("The Clerk issuer must use HTTPS")
        if bool(self.clerk_issuer) != bool(self.clerk_secret_key):
            raise ValueError("Configure both the Clerk issuer and the Clerk secret key")
        if (
            self.app_env == "production"
            and self.clerk_issuer
            and self.verity_app_url.scheme != "https"
        ):
            raise ValueError("The authenticated production web origin must use HTTPS")
        if bool(self.s3_access_key_id) != bool(self.s3_secret_access_key):
            raise ValueError("Provide both S3 credential settings or omit both")
        if self.celery_task_soft_time_limit >= self.celery_task_time_limit:
            raise ValueError("The Celery soft time limit must be below the hard time limit")
        if not (
            self.document_parse_timeout_seconds
            < self.ingestion_task_soft_seconds
            < self.ingestion_task_hard_seconds
            < self.ingestion_lease_seconds
        ):
            raise ValueError("Set parsing timeout < ingestion soft limit < hard limit < lease")
        if not (
            self.chunk_overlap_tokens < self.chunk_target_tokens <= self.chunk_max_tokens
            and self.chunk_min_preferred_tokens <= self.chunk_target_tokens
        ):
            raise ValueError("Require chunk overlap < target <= maximum and minimum <= target")
        if self.chunk_process_timeout_seconds + 10 >= self.chunk_execution_lease_seconds:
            raise ValueError("Chunk execution lease must exceed the hard task time limit")
        if self.embedding_timeout_seconds + 10 >= self.embedding_lease_seconds:
            raise ValueError("Embedding execution lease must exceed the hard task limit")
        if self.retrieval_default_top_k > self.retrieval_max_top_k:
            raise ValueError("The default Top-K exceeds the configured maximum")
        if not (
            self.retrieval_fusion_candidate_k
            <= self.retrieval_semantic_candidate_k + self.retrieval_lexical_candidate_k
            and self.retrieval_fusion_candidate_k
            <= self.reranker_max_candidates
            <= self.reranker_max_total_pairs
            and self.reranker_batch_size <= self.reranker_max_total_pairs
        ):
            raise ValueError("Retrieval and reranking candidate limits are inconsistent")
        if self.llm_max_output_tokens + 1024 >= self.retrieval_context_token_budget:
            raise ValueError("The context budget must reserve space for prompt and model output")
        if self.document_parser_provider == "docling" and self.docling_artifacts_path is None:
            raise ValueError("Set DOCLING_ARTIFACTS_PATH to preinstalled local model files")
        return self
