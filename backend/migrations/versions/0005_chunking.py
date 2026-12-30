"""Add durable chunk sets and source-grounded chunks."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_chunking"
down_revision = "0004_ingestion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_parsed_document_scope", "parsed_documents", ["workspace_id", "document_id", "id"]
    )
    op.create_table(
        "chunk_sets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("parsed_document_id", sa.Uuid(), nullable=False),
        sa.Column("strategy", sa.String(16), nullable=False),
        sa.Column("configuration", JSONB, nullable=False),
        sa.Column("configuration_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatch_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claim_token", sa.Uuid()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("failure_code", sa.String(64)),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("total_token_count", sa.Integer(), nullable=False),
        sa.Column("max_token_count", sa.Integer(), nullable=False),
        sa.Column("analysis", JSONB),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "parsed_document_id"],
            [
                "parsed_documents.workspace_id",
                "parsed_documents.document_id",
                "parsed_documents.id",
            ],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("parsed_document_id", "configuration_hash", name="uq_chunk_set_config"),
        sa.CheckConstraint("strategy IN ('fixed', 'structure')", name="ck_chunk_set_strategy"),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'retry_wait', 'completed', 'failed')",
            name="ck_chunk_set_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 "
            "AND attempt_count <= max_attempts",
            name="ck_chunk_set_attempts",
        ),
        sa.CheckConstraint(
            "(status = 'processing') = (claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_chunk_set_claim",
        ),
        sa.CheckConstraint(
            "(status = 'completed' AND chunk_count > 0 AND total_token_count > 0 "
            "AND max_token_count > 0 AND completed_at IS NOT NULL) OR "
            "(status <> 'completed' AND chunk_count = 0 AND total_token_count = 0 "
            "AND max_token_count = 0)",
            name="ck_chunk_set_counts",
        ),
    )
    op.create_index(
        "ix_chunk_set_document_strategy", "chunk_sets", ["workspace_id", "document_id", "strategy"]
    )
    op.create_index(
        "ix_chunk_set_dispatch", "chunk_sets", ["status", "available_at", "dispatch_after"]
    )
    op.create_index("ix_chunk_set_lease", "chunk_sets", ["status", "lease_expires_at"])
    op.create_table(
        "document_chunks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "chunk_set_id",
            sa.Uuid(),
            sa.ForeignKey("chunk_sets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("character_count", sa.Integer(), nullable=False),
        sa.Column("page_start", sa.Integer()),
        sa.Column("page_end", sa.Integer()),
        sa.Column("page_numbers", JSONB, nullable=False),
        sa.Column("section_path", JSONB, nullable=False),
        sa.Column("element_types", JSONB, nullable=False),
        sa.Column("source_segments", JSONB, nullable=False),
        sa.Column("mapping_quality", sa.String(16), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("details", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("chunk_set_id", "ordinal", name="uq_document_chunk_ordinal"),
        sa.CheckConstraint(
            "ordinal > 0 AND token_count > 0 AND character_count = char_length(text) "
            "AND character_count > 0",
            name="ck_document_chunk_counts",
        ),
        sa.CheckConstraint(
            "(page_start IS NULL AND page_end IS NULL) OR "
            "(page_start IS NOT NULL AND page_start >= 1 AND page_end IS NOT NULL "
            "AND page_end >= page_start)",
            name="ck_document_chunk_pages",
        ),
        sa.CheckConstraint(
            "mapping_quality IN ('exact', 'approximate', 'unavailable')",
            name="ck_document_chunk_mapping",
        ),
    )


def downgrade() -> None:
    op.drop_table("document_chunks")
    op.drop_table("chunk_sets")
    op.drop_constraint("uq_parsed_document_scope", "parsed_documents", type_="unique")
