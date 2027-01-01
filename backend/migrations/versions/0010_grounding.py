"""Persist scoped strict verification traces alongside published research answers."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010_grounding"
down_revision = "0009_citation_quotes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "research_verification_runs",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("configuration_hash", sa.String(64), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["retrieval_runs.id", "retrieval_runs.workspace_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id", "run_id", "role"],
            ["research_messages.id", "research_messages.run_id", "research_messages.role"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("role = 'assistant'", name="ck_verification_assistant"),
        sa.CheckConstraint(
            "status IN ('supported','partially_supported','conflicting_evidence',"
            "'insufficient_evidence','verification_unavailable')",
            name="ck_verification_status",
        ),
        sa.UniqueConstraint("message_id", name="uq_verification_message"),
    )


def downgrade() -> None:
    op.drop_table("research_verification_runs")
