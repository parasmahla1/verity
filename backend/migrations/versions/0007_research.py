"""Store private conversations and source-grounded retrieval runs."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_research"
down_revision: str | Sequence[str] | None = "0006_embeddings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_chunk_set_source",
        "chunk_sets",
        ["workspace_id", "document_id", "parsed_document_id", "id"],
    )
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "workspace_id", "created_by", name="uq_conversation_scope"),
    )
    op.create_index(
        "ix_conversations_owner_updated",
        "conversations",
        ["workspace_id", "created_by", "updated_at", "id"],
        unique=False,
    )
    op.create_table(
        "retrieval_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("configuration", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("configuration_hash", sa.String(length=64), nullable=False),
        sa.Column("requested_scope", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("llm_profile", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column("failure_code", sa.String(length=48), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending','retrieving','generating','completed',"
            "'failed','cancelled','invalidated')",
            name="ck_retrieval_status",
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id", "workspace_id", "created_by"],
            ["conversations.id", "conversations.workspace_id", "conversations.created_by"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "request_id", name="uq_retrieval_idempotency"),
        sa.UniqueConstraint("id", "workspace_id", name="uq_retrieval_run_scope"),
    )
    op.create_index(
        "ix_retrieval_history",
        "retrieval_runs",
        ["conversation_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "uq_retrieval_active_conversation",
        "retrieval_runs",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending','retrieving','generating')"),
    )
    op.create_table(
        "research_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=12), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("answer_status", sa.String(length=24), nullable=True),
        sa.Column("limitations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("role IN ('user','assistant')", name="ck_research_message_role"),
        sa.ForeignKeyConstraint(["run_id"], ["retrieval_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "run_id", "role", name="uq_research_message_scope"),
        sa.UniqueConstraint("run_id", "role", name="uq_research_message_role"),
    )
    op.create_table(
        "retrieval_candidates",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("parsed_document_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_set_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_id", sa.Uuid(), nullable=False),
        sa.Column("distance", sa.Float(), nullable=False),
        sa.Column("evidence_id", sa.String(length=8), nullable=True),
        sa.Column("exclusion_reason", sa.String(length=24), nullable=True),
        sa.CheckConstraint(
            "(evidence_id IS NOT NULL) <> (exclusion_reason IS NOT NULL)",
            name="ck_retrieval_candidate_selection",
        ),
        sa.CheckConstraint("rank > 0 AND distance BETWEEN 0 AND 2", name="ck_retrieval_candidate"),
        sa.ForeignKeyConstraint(
            ["chunk_set_id", "chunk_id"],
            ["document_chunks.chunk_set_id", "document_chunks.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["retrieval_runs.id", "retrieval_runs.workspace_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "parsed_document_id", "chunk_set_id"],
            [
                "chunk_sets.workspace_id",
                "chunk_sets.document_id",
                "chunk_sets.parsed_document_id",
                "chunk_sets.id",
            ],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "rank"),
        sa.UniqueConstraint("run_id", "evidence_id", name="uq_retrieval_evidence_id"),
    )
    op.create_index(
        "ix_retrieval_candidate_chunk",
        "retrieval_candidates",
        ["chunk_set_id", "chunk_id"],
        unique=False,
    )
    op.create_index(
        "ix_retrieval_source_document",
        "retrieval_candidates",
        ["workspace_id", "document_id", "run_id"],
        unique=False,
    )
    op.create_table(
        "research_citations",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_id", sa.String(length=8), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=12), nullable=False),
        sa.CheckConstraint("role = 'assistant'", name="ck_research_citation_role"),
        sa.ForeignKeyConstraint(
            ["message_id", "run_id", "role"],
            ["research_messages.id", "research_messages.run_id", "research_messages.role"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "evidence_id"],
            ["retrieval_candidates.run_id", "retrieval_candidates.evidence_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("message_id", "evidence_id"),
    )
    op.create_index(
        "ix_research_citation_candidate",
        "research_citations",
        ["run_id", "evidence_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_research_citation_candidate", table_name="research_citations")
    op.drop_table("research_citations")
    op.drop_index("ix_retrieval_source_document", table_name="retrieval_candidates")
    op.drop_index("ix_retrieval_candidate_chunk", table_name="retrieval_candidates")
    op.drop_table("retrieval_candidates")
    op.drop_table("research_messages")
    op.drop_index(
        "uq_retrieval_active_conversation",
        table_name="retrieval_runs",
        postgresql_where=sa.text("status IN ('pending','retrieving','generating')"),
    )
    op.drop_index("ix_retrieval_history", table_name="retrieval_runs")
    op.drop_table("retrieval_runs")
    op.drop_index("ix_conversations_owner_updated", table_name="conversations")
    op.drop_table("conversations")
    op.drop_constraint("uq_chunk_set_source", "chunk_sets", type_="unique")
