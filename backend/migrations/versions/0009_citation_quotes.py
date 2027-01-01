"""Store optional exact quotation offsets in the original retrieved chunk."""

import sqlalchemy as sa
from alembic import op

revision = "0009_citation_quotes"
down_revision = "0008_hybrid"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("research_citations", sa.Column("quote_start", sa.Integer(), nullable=True))
    op.add_column("research_citations", sa.Column("quote_end", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_research_citation_quote_offsets",
        "research_citations",
        "(quote_start IS NULL AND quote_end IS NULL) OR "
        "(quote_start IS NOT NULL AND quote_end IS NOT NULL AND "
        "quote_start >= 0 AND quote_end > quote_start)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_research_citation_quote_offsets", "research_citations", type_="check")
    op.drop_column("research_citations", "quote_end")
    op.drop_column("research_citations", "quote_start")
