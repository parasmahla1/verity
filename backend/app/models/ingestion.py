from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.workspaces import Base, Timestamps

ACTIVE_SQL = "status IN ('pending', 'running', 'retry_wait')"


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


ACTIVE_JOBS = (JobStatus.PENDING, JobStatus.RUNNING, JobStatus.RETRY_WAIT)


class IngestionJob(Timestamps, Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "document_id", "id", name="uq_ingestion_job_scope"),
        CheckConstraint(
            "status IN ('pending','running','retry_wait','succeeded','failed')",
            name="ck_ingestion_job_status",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 "
            "AND attempt_count <= max_attempts",
            name="ck_ingestion_attempts",
        ),
        CheckConstraint(
            "(status = 'running') = (claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_ingestion_claim",
        ),
        Index(
            "uq_ingestion_active_document",
            "document_id",
            unique=True,
            postgresql_where=text(ACTIVE_SQL),
        ),
        Index("ix_ingestion_document_history", "workspace_id", "document_id", "created_at", "id"),
        Index("ix_ingestion_dispatch", "status", "available_at", "dispatch_after"),
        Index("ix_ingestion_leases", "status", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID]
    document_id: Mapped[UUID]
    requested_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16))
    attempt_count: Mapped[int] = mapped_column(default=0)
    max_attempts: Mapped[int]
    parser_name: Mapped[str] = mapped_column(String(32))
    parser_version: Mapped[str] = mapped_column(String(100))
    configuration: Mapped[dict] = mapped_column(JSONB)
    failure_code: Mapped[str | None] = mapped_column(String(64))
    failure_message: Mapped[str | None] = mapped_column(String(255))
    celery_task_id: Mapped[str | None] = mapped_column(String(64))
    claim_token: Mapped[UUID | None]
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    dispatch_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ParsedDocument(Timestamps, Base):
    __tablename__ = "parsed_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "ingestion_job_id"],
            ["ingestion_jobs.workspace_id", "ingestion_jobs.document_id", "ingestion_jobs.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "document_id", name="uq_parsed_active_document"),
        UniqueConstraint("ingestion_job_id", name="uq_parsed_ingestion_job"),
        UniqueConstraint("workspace_id", "document_id", "id", name="uq_parsed_document_scope"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID]
    document_id: Mapped[UUID]
    ingestion_job_id: Mapped[UUID]
    parser_name: Mapped[str] = mapped_column(String(32))
    parser_version: Mapped[str] = mapped_column(String(100))
    parser_config: Mapped[dict] = mapped_column(JSONB)
    source_content_hash: Mapped[str] = mapped_column(String(64))
    page_count: Mapped[int]
    element_count: Mapped[int]
    character_count: Mapped[int]
    representation_version: Mapped[int]


class ParsedPage(Base):
    __tablename__ = "parsed_pages"
    __table_args__ = (
        CheckConstraint(
            "page_number >= 1 AND width > 0 AND height > 0", name="ck_parsed_page_geometry"
        ),
        CheckConstraint("rotation IN (0,90,180,270)", name="ck_parsed_page_rotation"),
    )

    parsed_document_id: Mapped[UUID] = mapped_column(
        ForeignKey("parsed_documents.id", ondelete="CASCADE"),
        primary_key=True,
    )
    page_number: Mapped[int] = mapped_column(primary_key=True)
    width: Mapped[float] = mapped_column(Float)
    height: Mapped[float] = mapped_column(Float)
    rotation: Mapped[int]
    geometry: Mapped[dict] = mapped_column(JSONB)


class ParsedElement(Base):
    __tablename__ = "parsed_elements"
    __table_args__ = (
        CheckConstraint("reading_order >= 1", name="ck_parsed_reading_order"),
        CheckConstraint(
            "element_type IN ('title','heading','paragraph','list_item','table','caption',"
            "'header','footer','unknown')",
            name="ck_parsed_element_type",
        ),
    )

    parsed_document_id: Mapped[UUID] = mapped_column(
        ForeignKey("parsed_documents.id", ondelete="CASCADE"),
        primary_key=True,
    )
    reading_order: Mapped[int] = mapped_column(primary_key=True)
    element_type: Mapped[str] = mapped_column(String(16))
    source_text: Mapped[str] = mapped_column(Text)
    section_path: Mapped[list] = mapped_column(JSONB)
    page_numbers: Mapped[list] = mapped_column(JSONB)
    source_regions: Mapped[list] = mapped_column(JSONB)
    metadata_json: Mapped[dict] = mapped_column("metadata", JSONB)
