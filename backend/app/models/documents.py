from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.workspaces import Base, Timestamps


class StorageStatus(StrEnum):
    UPLOADING = "uploading"
    UPLOADED = "uploaded"
    UPLOAD_FAILED = "upload_failed"
    DELETING = "deleting"
    DELETE_FAILED = "delete_failed"


class IngestionStatus(StrEnum):
    NOT_STARTED = "not_started"
    PENDING = "pending"
    PROCESSING = "processing"
    RETRY_WAIT = "retry_wait"
    PARSED = "parsed"
    FAILED = "failed"


class Document(Timestamps, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "content_hash", name="uq_documents_workspace_content"),
        CheckConstraint("size_bytes > 0", name="ck_documents_size"),
        CheckConstraint("content_type = 'application/pdf'", name="ck_documents_content_type"),
        CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="ck_documents_content_hash"),
        CheckConstraint(
            "storage_status IN ('uploading', 'uploaded', 'upload_failed', "
            "'deleting', 'delete_failed')",
            name="ck_documents_storage_status",
        ),
        CheckConstraint(
            "ingestion_status IN ('not_started','pending','processing',"
            "'retry_wait','parsed','failed')",
            name="ck_documents_ingestion_status",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_documents_workspace_id"),
        CheckConstraint(
            "storage_status <> 'uploaded' OR uploaded_at IS NOT NULL",
            name="ck_documents_uploaded_at",
        ),
        Index("ix_documents_workspace_created", "workspace_id", "created_at", "id"),
        Index("ix_documents_storage_updated", "storage_status", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="RESTRICT"))
    uploaded_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(String(255))
    original_filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(160), unique=True)
    content_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    content_hash: Mapped[str] = mapped_column(String(64))
    storage_status: Mapped[str] = mapped_column(String(20))
    ingestion_status: Mapped[str] = mapped_column(String(20), default=IngestionStatus.NOT_STARTED)
    ingestion_failure_code: Mapped[str | None] = mapped_column(String(64))
    failure_code: Mapped[str | None] = mapped_column(String(64))
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
