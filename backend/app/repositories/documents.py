from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.documents import Document, StorageStatus


def find(db: Session, workspace_id: UUID, document_id: UUID) -> Document | None:
    return db.scalar(
        select(Document).where(Document.workspace_id == workspace_id, Document.id == document_id)
    )


def find_content(db: Session, workspace_id: UUID, content_hash: str) -> Document | None:
    return db.scalar(
        select(Document).where(
            Document.workspace_id == workspace_id, Document.content_hash == content_hash
        )
    )


def has_documents(db: Session, workspace_id: UUID) -> bool:
    return (
        db.scalar(select(Document.id).where(Document.workspace_id == workspace_id).limit(1))
        is not None
    )


def list_page(
    db: Session,
    workspace_id: UUID,
    page: int,
    page_size: int,
    query: str | None,
    status: StorageStatus | None,
) -> list[Document]:
    statement = select(Document).where(Document.workspace_id == workspace_id)
    if query:
        statement = statement.where(Document.name.icontains(query, autoescape=True))
    if status:
        statement = statement.where(Document.storage_status == status)
    return list(
        db.scalars(
            statement.order_by(Document.created_at.desc(), Document.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
        )
    )
