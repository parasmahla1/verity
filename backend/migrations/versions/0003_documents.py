"""Add workspace document reservations and lifecycle state."""

import sqlalchemy as sa
from alembic import op

revision = "0003_documents"
down_revision = "0002_workspaces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "uploaded_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("storage_key", sa.String(160), nullable=False, unique=True),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("storage_status", sa.String(20), nullable=False),
        sa.Column("ingestion_status", sa.String(20), nullable=False),
        sa.Column("failure_code", sa.String(64)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("uploaded_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("workspace_id", "content_hash", name="uq_documents_workspace_content"),
        sa.CheckConstraint("size_bytes > 0", name="ck_documents_size"),
        sa.CheckConstraint("content_type = 'application/pdf'", name="ck_documents_content_type"),
        sa.CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="ck_documents_content_hash"),
        sa.CheckConstraint(
            "storage_status IN ('uploading', 'uploaded', 'upload_failed', "
            "'deleting', 'delete_failed')",
            name="ck_documents_storage_status",
        ),
        sa.CheckConstraint(
            "ingestion_status = 'not_started'", name="ck_documents_ingestion_status"
        ),
        sa.CheckConstraint(
            "storage_status <> 'uploaded' OR uploaded_at IS NOT NULL",
            name="ck_documents_uploaded_at",
        ),
    )
    op.create_index(
        "ix_documents_workspace_created", "documents", ["workspace_id", "created_at", "id"]
    )
    op.create_index("ix_documents_storage_updated", "documents", ["storage_status", "updated_at"])


def downgrade() -> None:
    # A downgrade with document records would discard the only references to private objects.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM documents) THEN
                RAISE EXCEPTION 'Remove documents and reconcile storage before downgrading';
            END IF;
        END
        $$;
    """)
    op.drop_table("documents")
