from datetime import datetime
from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.workspaces import Base, Timestamps


class EmbeddingProfile(Base):
    __tablename__ = "embedding_profiles"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    configuration_hash: Mapped[str] = mapped_column(String(64), unique=True)
    configuration: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EmbeddingSet(Timestamps, Base):
    __tablename__ = "embedding_sets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "chunk_set_id"],
            ["chunk_sets.workspace_id", "chunk_sets.document_id", "chunk_sets.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("chunk_set_id", "profile_id", name="uq_embedding_set_profile"),
        UniqueConstraint(
            "id", "workspace_id", "chunk_set_id", "profile_id", name="uq_embedding_set_scope"
        ),
        CheckConstraint(
            "status IN ('pending','processing','retry_wait','completed','failed')",
            name="ck_embedding_set_status",
        ),
        CheckConstraint(
            "attempt_count BETWEEN 0 AND max_attempts AND max_attempts BETWEEN 1 AND 10",
            name="ck_embedding_set_attempts",
        ),
        CheckConstraint(
            "(status = 'processing') = (claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_embedding_set_ownership",
        ),
        CheckConstraint(
            "expected_chunk_count > 0 AND cache_hit_count >= 0 AND computed_count >= 0 "
            "AND ((status = 'completed' AND completed_at IS NOT NULL "
            "AND cache_hit_count + computed_count = expected_chunk_count) OR "
            "(status <> 'completed' AND cache_hit_count = 0 AND computed_count = 0))",
            name="ck_embedding_set_counts",
        ),
        Index("ix_embedding_set_workspace_document", "workspace_id", "document_id", "profile_id"),
        Index("ix_embedding_set_profile", "profile_id"),
        Index("ix_embedding_set_dispatch", "status", "available_at", "dispatch_after"),
        Index("ix_embedding_set_lease", "status", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    document_id: Mapped[UUID]
    chunk_set_id: Mapped[UUID]
    profile_id: Mapped[UUID] = mapped_column(ForeignKey("embedding_profiles.id"))
    status: Mapped[str] = mapped_column(String(16))
    expected_chunk_count: Mapped[int]
    cache_hit_count: Mapped[int] = mapped_column(default=0)
    computed_count: Mapped[int] = mapped_column(default=0)
    attempt_count: Mapped[int] = mapped_column(default=0)
    max_attempts: Mapped[int]
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    dispatch_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(64))
    metrics: Mapped[dict | None] = mapped_column(JSONB)


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["embedding_set_id", "workspace_id", "chunk_set_id", "profile_id"],
            [
                "embedding_sets.id",
                "embedding_sets.workspace_id",
                "embedding_sets.chunk_set_id",
                "embedding_sets.profile_id",
            ],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["chunk_set_id", "chunk_id"],
            ["document_chunks.chunk_set_id", "document_chunks.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "input_token_count BETWEEN 1 AND 512 AND abs(vector_norm(embedding) - 1) <= 0.00001",
            name="ck_chunk_embedding_vector",
        ),
        Index("ix_chunk_embedding_chunk", "chunk_set_id", "chunk_id"),
        Index("ix_chunk_embedding_cache", "workspace_id", "profile_id", "input_hash"),
        Index(
            "ix_chunk_embedding_cosine",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_with={"m": 16, "ef_construction": 64},
        ),
    )

    embedding_set_id: Mapped[UUID] = mapped_column(primary_key=True)
    chunk_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    chunk_set_id: Mapped[UUID]
    profile_id: Mapped[UUID]
    input_hash: Mapped[str] = mapped_column(String(64))
    input_token_count: Mapped[int]
    embedding: Mapped[list[float]] = mapped_column(VECTOR(384))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
