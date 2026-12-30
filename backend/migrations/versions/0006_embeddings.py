"""Store versioned embeddings and index them with cosine HNSW."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql

revision: str = "0006_embeddings"
down_revision: str | Sequence[str] | None = "0005_chunking"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_chunk_set_scope", "chunk_sets", ["workspace_id", "document_id", "id"]
    )
    op.create_unique_constraint("uq_chunk_scope", "document_chunks", ["chunk_set_id", "id"])
    op.create_table(
        "embedding_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("configuration_hash", sa.String(length=64), nullable=False),
        sa.Column("configuration", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("configuration_hash"),
    )
    op.create_table(
        "embedding_sets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_set_id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("expected_chunk_count", sa.Integer(), nullable=False),
        sa.Column("cache_hit_count", sa.Integer(), nullable=False),
        sa.Column("computed_count", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatch_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_code", sa.String(length=64), nullable=True),
        sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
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
            "(status = 'processing') = (claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_embedding_set_ownership",
        ),
        sa.CheckConstraint(
            "expected_chunk_count > 0 AND cache_hit_count >= 0 AND computed_count >= 0 "
            "AND ((status = 'completed' AND completed_at IS NOT NULL "
            "AND cache_hit_count + computed_count = expected_chunk_count) OR "
            "(status <> 'completed' AND cache_hit_count = 0 AND computed_count = 0))",
            name="ck_embedding_set_counts",
        ),
        sa.CheckConstraint(
            "status IN ('pending','processing','retry_wait','completed','failed')",
            name="ck_embedding_set_status",
        ),
        sa.CheckConstraint(
            "attempt_count BETWEEN 0 AND max_attempts AND max_attempts BETWEEN 1 AND 10",
            name="ck_embedding_set_attempts",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["embedding_profiles.id"],
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "chunk_set_id"],
            ["chunk_sets.workspace_id", "chunk_sets.document_id", "chunk_sets.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chunk_set_id", "profile_id", name="uq_embedding_set_profile"),
        sa.UniqueConstraint(
            "id", "workspace_id", "chunk_set_id", "profile_id", name="uq_embedding_set_scope"
        ),
    )
    op.create_index(
        "ix_embedding_set_dispatch",
        "embedding_sets",
        ["status", "available_at", "dispatch_after"],
        unique=False,
    )
    op.create_index(
        "ix_embedding_set_lease", "embedding_sets", ["status", "lease_expires_at"], unique=False
    )
    op.create_index("ix_embedding_set_profile", "embedding_sets", ["profile_id"], unique=False)
    op.create_index(
        "ix_embedding_set_workspace_document",
        "embedding_sets",
        ["workspace_id", "document_id", "profile_id"],
        unique=False,
    )
    op.create_table(
        "chunk_embeddings",
        sa.Column("embedding_set_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_set_id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("input_token_count", sa.Integer(), nullable=False),
        sa.Column("embedding", VECTOR(384), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "input_token_count BETWEEN 1 AND 512 AND abs(vector_norm(embedding) - 1) <= 0.00001",
            name="ck_chunk_embedding_vector",
        ),
        sa.ForeignKeyConstraint(
            ["chunk_set_id", "chunk_id"],
            ["document_chunks.chunk_set_id", "document_chunks.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["embedding_set_id", "workspace_id", "chunk_set_id", "profile_id"],
            [
                "embedding_sets.id",
                "embedding_sets.workspace_id",
                "embedding_sets.chunk_set_id",
                "embedding_sets.profile_id",
            ],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("embedding_set_id", "chunk_id"),
    )
    op.create_index(
        "ix_chunk_embedding_cache",
        "chunk_embeddings",
        ["workspace_id", "profile_id", "input_hash"],
        unique=False,
    )
    op.create_index(
        "ix_chunk_embedding_chunk", "chunk_embeddings", ["chunk_set_id", "chunk_id"], unique=False
    )
    op.create_index(
        "ix_chunk_embedding_cosine",
        "chunk_embeddings",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_with={"m": 16, "ef_construction": 64},
    )


def downgrade() -> None:
    op.drop_index(
        "ix_chunk_embedding_cosine",
        table_name="chunk_embeddings",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_with={"m": 16, "ef_construction": 64},
    )
    op.drop_index("ix_chunk_embedding_chunk", table_name="chunk_embeddings")
    op.drop_index("ix_chunk_embedding_cache", table_name="chunk_embeddings")
    op.drop_table("chunk_embeddings")
    op.drop_index("ix_embedding_set_workspace_document", table_name="embedding_sets")
    op.drop_index("ix_embedding_set_profile", table_name="embedding_sets")
    op.drop_index("ix_embedding_set_lease", table_name="embedding_sets")
    op.drop_index("ix_embedding_set_dispatch", table_name="embedding_sets")
    op.drop_table("embedding_sets")
    op.drop_table("embedding_profiles")
    op.drop_constraint("uq_chunk_scope", "document_chunks", type_="unique")
    op.drop_constraint("uq_chunk_set_scope", "chunk_sets", type_="unique")
