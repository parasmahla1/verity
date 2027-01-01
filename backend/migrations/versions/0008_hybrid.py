"""Index chunk text and store per-stage retrieval rankings."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_hybrid"
down_revision = "0007_research"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "document_chunks",
        sa.Column(
            "search_vector",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('pg_catalog.english'::regconfig, normalize(text, NFKC))",
                persisted=True,
            ),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_document_chunks_search_vector",
        "document_chunks",
        ["search_vector"],
        postgresql_using="gin",
    )
    op.alter_column("retrieval_candidates", "distance", existing_type=sa.Float(), nullable=True)
    op.add_column("retrieval_candidates", sa.Column("ranking", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    # Historical lexical-only candidates have no cosine distance. Keep them meaningful if
    # this migration is reapplied, and refuse a lossy downgrade when they exist.
    op.alter_column("retrieval_candidates", "distance", existing_type=sa.Float(), nullable=False)
    op.drop_column("retrieval_candidates", "ranking")
    op.drop_index("ix_document_chunks_search_vector", table_name="document_chunks")
    op.drop_column("document_chunks", "search_vector")
