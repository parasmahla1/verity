from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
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


class Conversation(Timestamps, Base):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("id", "workspace_id", "created_by", name="uq_conversation_scope"),
        Index("ix_conversations_owner_updated", "workspace_id", "created_by", "updated_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120))


class RetrievalRun(Timestamps, Base):
    __tablename__ = "retrieval_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "workspace_id", "created_by"],
            ["conversations.id", "conversations.workspace_id", "conversations.created_by"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_retrieval_run_scope"),
        UniqueConstraint("conversation_id", "request_id", name="uq_retrieval_idempotency"),
        CheckConstraint(
            "status IN ('pending','retrieving','generating','completed',"
            "'failed','cancelled','invalidated')",
            name="ck_retrieval_status",
        ),
        Index("ix_retrieval_history", "conversation_id", "created_at", "id"),
        Index(
            "uq_retrieval_active_conversation",
            "conversation_id",
            unique=True,
            postgresql_where=text("status IN ('pending','retrieving','generating')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID]
    conversation_id: Mapped[UUID]
    created_by: Mapped[UUID]
    request_id: Mapped[UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    configuration: Mapped[dict] = mapped_column(JSONB)
    configuration_hash: Mapped[str] = mapped_column(String(64))
    requested_scope: Mapped[dict] = mapped_column(JSONB)
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict)
    llm_profile: Mapped[dict | None] = mapped_column(JSONB)
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    failure_code: Mapped[str | None] = mapped_column(String(48))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(Timestamps, Base):
    __tablename__ = "research_messages"
    __table_args__ = (
        UniqueConstraint("run_id", "role", name="uq_research_message_role"),
        UniqueConstraint("id", "run_id", "role", name="uq_research_message_scope"),
        CheckConstraint("role IN ('user','assistant')", name="ck_research_message_role"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("retrieval_runs.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(12))
    content: Mapped[str] = mapped_column(Text)
    answer_status: Mapped[str | None] = mapped_column(String(24))
    limitations: Mapped[list] = mapped_column(JSONB, default=list)


class Candidate(Base):
    __tablename__ = "retrieval_candidates"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["retrieval_runs.id", "retrieval_runs.workspace_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id", "parsed_document_id", "chunk_set_id"],
            [
                "chunk_sets.workspace_id",
                "chunk_sets.document_id",
                "chunk_sets.parsed_document_id",
                "chunk_sets.id",
            ],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["chunk_set_id", "chunk_id"],
            ["document_chunks.chunk_set_id", "document_chunks.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("run_id", "evidence_id", name="uq_retrieval_evidence_id"),
        CheckConstraint("rank > 0 AND distance BETWEEN 0 AND 2", name="ck_retrieval_candidate"),
        CheckConstraint(
            "(evidence_id IS NOT NULL) <> (exclusion_reason IS NOT NULL)",
            name="ck_retrieval_candidate_selection",
        ),
        Index("ix_retrieval_source_document", "workspace_id", "document_id", "run_id"),
        Index("ix_retrieval_candidate_chunk", "chunk_set_id", "chunk_id"),
    )

    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    rank: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    document_id: Mapped[UUID]
    parsed_document_id: Mapped[UUID]
    chunk_set_id: Mapped[UUID]
    chunk_id: Mapped[UUID]
    distance: Mapped[float | None]
    ranking: Mapped[dict | None] = mapped_column(JSONB)
    evidence_id: Mapped[str | None] = mapped_column(String(8))
    exclusion_reason: Mapped[str | None] = mapped_column(String(24))


class Citation(Base):
    __tablename__ = "research_citations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["message_id", "run_id", "role"],
            ["research_messages.id", "research_messages.run_id", "research_messages.role"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["run_id", "evidence_id"],
            ["retrieval_candidates.run_id", "retrieval_candidates.evidence_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("role = 'assistant'", name="ck_research_citation_role"),
        CheckConstraint(
            "(quote_start IS NULL AND quote_end IS NULL) OR "
            "(quote_start IS NOT NULL AND quote_end IS NOT NULL AND "
            "quote_start >= 0 AND quote_end > quote_start)",
            name="ck_research_citation_quote_offsets",
        ),
        Index("ix_research_citation_candidate", "run_id", "evidence_id"),
    )

    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    evidence_id: Mapped[str] = mapped_column(String(8), primary_key=True)
    run_id: Mapped[UUID]
    role: Mapped[str] = mapped_column(String(12), default="assistant")
    quote_start: Mapped[int | None]
    quote_end: Mapped[int | None]


class VerificationRun(Timestamps, Base):
    __tablename__ = "research_verification_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["retrieval_runs.id", "retrieval_runs.workspace_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["message_id", "run_id", "role"],
            ["research_messages.id", "research_messages.run_id", "research_messages.role"],
            ondelete="CASCADE",
        ),
        CheckConstraint("role = 'assistant'", name="ck_verification_assistant"),
        CheckConstraint(
            "status IN ('supported','partially_supported','conflicting_evidence',"
            "'insufficient_evidence','verification_unavailable')",
            name="ck_verification_status",
        ),
        UniqueConstraint("message_id", name="uq_verification_message"),
    )

    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    message_id: Mapped[UUID]
    role: Mapped[str] = mapped_column(String(12), default="assistant")
    status: Mapped[str] = mapped_column(String(24))
    configuration_hash: Mapped[str] = mapped_column(String(64))
    record: Mapped[dict] = mapped_column(JSONB)
