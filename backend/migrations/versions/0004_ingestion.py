"""Add durable ingestion jobs and the active parsed representation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_ingestion"
down_revision = "0003_documents"
branch_labels = None
depends_on = None


def timestamp(name, *, nullable=True, default=None):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, server_default=default)


def audit_columns():
    return (
        timestamp("created_at", nullable=False, default=sa.func.now()),
        timestamp("updated_at", nullable=False, default=sa.func.now()),
    )


def upgrade():
    op.add_column("documents", sa.Column("ingestion_failure_code", sa.String(64)))
    op.drop_constraint("ck_documents_ingestion_status", "documents", type_="check")
    op.create_check_constraint(
        "ck_documents_ingestion_status",
        "documents",
        "ingestion_status IN ('not_started','pending','processing','retry_wait','parsed','failed')",
    )
    op.create_unique_constraint("uq_documents_workspace_id", "documents", ["workspace_id", "id"])
    op.create_table(
        "ingestion_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("parser_name", sa.String(32), nullable=False),
        sa.Column("parser_version", sa.String(100), nullable=False),
        sa.Column("configuration", postgresql.JSONB(), nullable=False),
        sa.Column("failure_code", sa.String(64)),
        sa.Column("failure_message", sa.String(255)),
        sa.Column("celery_task_id", sa.String(64)),
        sa.Column("claim_token", sa.Uuid()),
        timestamp("available_at", nullable=False),
        timestamp("dispatch_after", nullable=False),
        *(
            timestamp(name)
            for name in ("claimed_at", "lease_expires_at", "started_at", "completed_at")
        ),
        *audit_columns(),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("workspace_id", "document_id", "id", name="uq_ingestion_job_scope"),
        sa.CheckConstraint(
            "status IN ('pending','running','retry_wait','succeeded','failed')",
            name="ck_ingestion_job_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 "
            "AND attempt_count <= max_attempts",
            name="ck_ingestion_attempts",
        ),
        sa.CheckConstraint(
            "(status = 'running') = (claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_ingestion_claim",
        ),
    )
    op.create_index(
        "uq_ingestion_active_document",
        "ingestion_jobs",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running', 'retry_wait')"),
    )
    op.create_index(
        "ix_ingestion_document_history",
        "ingestion_jobs",
        ["workspace_id", "document_id", "created_at", "id"],
    )
    op.create_index(
        "ix_ingestion_dispatch", "ingestion_jobs", ["status", "available_at", "dispatch_after"]
    )
    op.create_index("ix_ingestion_leases", "ingestion_jobs", ["status", "lease_expires_at"])
    op.create_table(
        "parsed_documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("ingestion_job_id", sa.Uuid(), nullable=False),
        sa.Column("parser_name", sa.String(32), nullable=False),
        sa.Column("parser_version", sa.String(100), nullable=False),
        sa.Column("parser_config", postgresql.JSONB(), nullable=False),
        sa.Column("source_content_hash", sa.String(64), nullable=False),
        *(
            sa.Column(name, sa.Integer(), nullable=False)
            for name in ("page_count", "element_count", "character_count", "representation_version")
        ),
        *audit_columns(),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id", "ingestion_job_id"],
            ["ingestion_jobs.workspace_id", "ingestion_jobs.document_id", "ingestion_jobs.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("workspace_id", "document_id", name="uq_parsed_active_document"),
        sa.UniqueConstraint("ingestion_job_id", name="uq_parsed_ingestion_job"),
    )
    op.create_table(
        "parsed_pages",
        sa.Column(
            "parsed_document_id",
            sa.Uuid(),
            sa.ForeignKey("parsed_documents.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("page_number", sa.Integer(), primary_key=True),
        sa.Column("width", sa.Float(), nullable=False),
        sa.Column("height", sa.Float(), nullable=False),
        sa.Column("rotation", sa.Integer(), nullable=False),
        sa.Column("geometry", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint(
            "page_number >= 1 AND width > 0 AND height > 0", name="ck_parsed_page_geometry"
        ),
        sa.CheckConstraint("rotation IN (0,90,180,270)", name="ck_parsed_page_rotation"),
    )
    op.create_table(
        "parsed_elements",
        sa.Column(
            "parsed_document_id",
            sa.Uuid(),
            sa.ForeignKey("parsed_documents.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("reading_order", sa.Integer(), primary_key=True),
        sa.Column("element_type", sa.String(16), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        *(
            sa.Column(name, postgresql.JSONB(), nullable=False)
            for name in ("section_path", "page_numbers", "source_regions", "metadata")
        ),
        sa.CheckConstraint("reading_order >= 1", name="ck_parsed_reading_order"),
        sa.CheckConstraint(
            "element_type IN ('title','heading','paragraph','list_item','table',"
            "'caption','header','footer','unknown')",
            name="ck_parsed_element_type",
        ),
    )


def downgrade():
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM ingestion_jobs) THEN
                RAISE EXCEPTION 'Downgrade would discard ingestion data';
            END IF;
        END
        $$;
    """)
    for table in ("parsed_elements", "parsed_pages", "parsed_documents", "ingestion_jobs"):
        op.drop_table(table)
    op.drop_column("documents", "ingestion_failure_code")
    op.drop_constraint("uq_documents_workspace_id", "documents", type_="unique")
    op.drop_constraint("ck_documents_ingestion_status", "documents", type_="check")
    op.create_check_constraint(
        "ck_documents_ingestion_status", "documents", "ingestion_status = 'not_started'"
    )
