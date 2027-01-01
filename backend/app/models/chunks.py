from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.models.workspaces import Base, Timestamps

SEARCH_VECTOR = "to_tsvector('pg_catalog.english'::regconfig, normalize(text, NFKC))"


class ChunkStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    RETRY_WAIT = "retry_wait"
    COMPLETED = "completed"
    FAILED = "failed"


class ChunkSet(Timestamps, Base):
    __tablename__ = "chunk_sets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "parsed_document_id"],
            [
                "parsed_documents.workspace_id",
                "parsed_documents.document_id",
                "parsed_documents.id",
            ],
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "document_id", "id", name="uq_chunk_set_scope"),
        UniqueConstraint(
            "workspace_id", "document_id", "parsed_document_id", "id", name="uq_chunk_set_source"
        ),
        UniqueConstraint("parsed_document_id", "configuration_hash", name="uq_chunk_set_config"),
        CheckConstraint("strategy IN ('fixed', 'structure')", name="ck_chunk_set_strategy"),
        CheckConstraint(
            "status IN ('pending', 'processing', 'retry_wait', 'completed', 'failed')",
            name="ck_chunk_set_status",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 "
            "AND attempt_count <= max_attempts",
            name="ck_chunk_set_attempts",
        ),
        CheckConstraint(
            "(status = 'processing') = (claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_chunk_set_claim",
        ),
        CheckConstraint(
            "(status = 'completed' AND chunk_count > 0 AND total_token_count > 0 "
            "AND max_token_count > 0 AND completed_at IS NOT NULL) OR "
            "(status <> 'completed' AND chunk_count = 0 AND total_token_count = 0 "
            "AND max_token_count = 0)",
            name="ck_chunk_set_counts",
        ),
        Index("ix_chunk_set_document_strategy", "workspace_id", "document_id", "strategy"),
        Index("ix_chunk_set_dispatch", "status", "available_at", "dispatch_after"),
        Index("ix_chunk_set_lease", "status", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    document_id: Mapped[UUID]
    parsed_document_id: Mapped[UUID]
    strategy: Mapped[str] = mapped_column(String(16))
    configuration: Mapped[dict] = mapped_column(JSONB)
    configuration_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    attempt_count: Mapped[int] = mapped_column(default=0)
    max_attempts: Mapped[int]
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    dispatch_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(64))
    chunk_count: Mapped[int] = mapped_column(default=0)
    total_token_count: Mapped[int] = mapped_column(default=0)
    max_token_count: Mapped[int] = mapped_column(default=0)
    analysis: Mapped[dict | None] = mapped_column(JSONB)


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        Index("ix_document_chunks_search_vector", "search_vector", postgresql_using="gin"),
        UniqueConstraint("chunk_set_id", "id", name="uq_chunk_scope"),
        UniqueConstraint("chunk_set_id", "ordinal", name="uq_document_chunk_ordinal"),
        CheckConstraint(
            "ordinal > 0 AND token_count > 0 AND character_count = char_length(text) "
            "AND character_count > 0",
            name="ck_document_chunk_counts",
        ),
        CheckConstraint(
            "(page_start IS NULL AND page_end IS NULL) OR "
            "(page_start IS NOT NULL AND page_start >= 1 AND page_end IS NOT NULL "
            "AND page_end >= page_start)",
            name="ck_document_chunk_pages",
        ),
        CheckConstraint(
            "mapping_quality IN ('exact', 'approximate', 'unavailable')",
            name="ck_document_chunk_mapping",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    chunk_set_id: Mapped[UUID] = mapped_column(ForeignKey("chunk_sets.id", ondelete="CASCADE"))
    ordinal: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    search_vector: Mapped[str] = deferred(
        mapped_column(TSVECTOR, Computed(SEARCH_VECTOR, persisted=True), nullable=False)
    )
    token_count: Mapped[int]
    character_count: Mapped[int]
    page_start: Mapped[int | None]
    page_end: Mapped[int | None]
    page_numbers: Mapped[list] = mapped_column(JSONB)
    section_path: Mapped[list] = mapped_column(JSONB)
    element_types: Mapped[list] = mapped_column(JSONB)
    source_segments: Mapped[list] = mapped_column(JSONB)
    mapping_quality: Mapped[str] = mapped_column(String(16))
    content_hash: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
