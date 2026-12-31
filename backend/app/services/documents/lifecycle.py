from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import Engine, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.core.permissions import Permission
from app.models.documents import Document, StorageStatus
from app.models.workspaces import User
from app.repositories import documents as repo
from app.schemas.documents import DocumentPage, DocumentView
from app.services.chunking.jobs import prepare_deletion as prepare_chunk_deletion
from app.services.documents.uploads import ValidatedUpload
from app.services.embeddings.jobs import prepare_deletion as prepare_embedding_deletion
from app.services.ingestion.jobs import document_lock, prepare_deletion, queue_document
from app.services.research.history import invalidate_source
from app.services.storage import PDF_TYPE, ObjectMetadata, S3Storage, StorageError
from app.services.workspaces import require_access

UPLOAD_UNCONFIRMED = "upload_unconfirmed"
UPLOAD_MISSING = "upload_missing"
UPLOAD_MISMATCH = "storage_metadata_mismatch"
DELETE_UNCONFIRMED = "delete_unconfirmed"


def busy() -> ApplicationError:
    return ApplicationError(
        409, "document_busy", "A storage operation is in progress. Try again shortly."
    )


def unavailable(code: str, message: str) -> ApplicationError:
    return ApplicationError(503, code, message)


def duplicate(document: Document) -> ApplicationError:
    return ApplicationError(
        409,
        "duplicate_document",
        "This PDF already has a document record in the workspace.",
        details={"document_id": str(document.id)},
    )


@contextmanager
def operation(engine: Engine, workspace_id: UUID, digest: str) -> Iterator[Session | None]:
    """Serialize storage operations while leaving the database transaction idle during S3 I/O."""
    identity = sha256(workspace_id.bytes + bytes.fromhex(digest)).digest()
    key = int.from_bytes(identity[:8], byteorder="big", signed=True)
    with engine.connect() as connection:
        with connection.begin():
            acquired = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
        if not acquired:
            yield None
            return
        try:
            with Session(bind=connection, expire_on_commit=False) as session:
                yield session
        finally:
            try:
                with connection.begin():
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            except SQLAlchemyError:
                connection.invalidate()
                raise


def require_document(db: Session, workspace_id: UUID, document_id: UUID) -> Document:
    document = repo.find(db, workspace_id, document_id)
    if document is None:
        raise ApplicationError(404, "document_not_found", "Document not found in this workspace.")
    return document


def list_documents(
    db: Session,
    workspace_id: UUID,
    user: User,
    page: int,
    page_size: int,
    query: str | None,
    status: StorageStatus | None,
) -> DocumentPage:
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_READ)
        rows = repo.list_page(db, workspace_id, page, page_size, query, status)
        return DocumentPage(
            items=[DocumentView.model_validate(row) for row in rows[:page_size]],
            page=page,
            page_size=page_size,
            has_more=len(rows) > page_size,
        )


def get_document(db: Session, workspace_id: UUID, document_id: UUID, user: User) -> DocumentView:
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_READ)
        return DocumentView.model_validate(require_document(db, workspace_id, document_id))


def rename_document(
    db: Session, workspace_id: UUID, document_id: UUID, user: User, name: str
) -> DocumentView:
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_UPDATE, write=True)
        document = require_document(db, workspace_id, document_id)
        if document.storage_status != StorageStatus.UPLOADED:
            raise ApplicationError(
                409, "document_unavailable", "Only uploaded documents can be renamed."
            )
        document.name = name
        db.flush()
        return DocumentView.model_validate(document)


def metadata_matches(document: Document, metadata: ObjectMetadata | None) -> bool:
    return metadata == ObjectMetadata(
        document.size_bytes, document.content_type, document.content_hash
    )


def finalize_upload(db: Session, document: Document, settings: Settings) -> DocumentView:
    document.storage_status = StorageStatus.UPLOADED
    document.failure_code = None
    document.uploaded_at = datetime.now(UTC)
    db.flush()
    queue_document(db, document, settings, document.uploaded_by)
    return DocumentView.model_validate(document)


def reserve_document(
    db: Session, workspace_id: UUID, user: User, upload: ValidatedUpload, cutoff: datetime
) -> Document:
    require_access(db, workspace_id, user, Permission.DOCUMENTS_UPLOAD, write=True)
    document = repo.find_content(db, workspace_id, upload.digest)
    if document is None:
        document_id = uuid4()
        document = Document(
            id=document_id,
            workspace_id=workspace_id,
            uploaded_by=user.id,
            name=upload.filename,
            original_filename=upload.filename,
            content_type=PDF_TYPE,
            size_bytes=upload.size,
            content_hash=upload.digest,
            storage_key=f"workspaces/{workspace_id}/documents/{document_id}/original.pdf",
        )
        db.add(document)
    elif document.storage_status != StorageStatus.UPLOAD_FAILED:
        raise duplicate(document)
    elif document.failure_code == UPLOAD_UNCONFIRMED and document.updated_at > cutoff:
        raise ApplicationError(
            409,
            "upload_settling",
            "Wait for storage to settle before retrying this upload.",
            details={"document_id": str(document.id)},
        )

    document.storage_status = StorageStatus.UPLOADING
    document.failure_code = None
    return document


def upload_document(
    db: Session,
    storage: S3Storage,
    settings: Settings,
    workspace_id: UUID,
    user: User,
    upload: ValidatedUpload,
) -> DocumentView:
    with operation(db.get_bind(), workspace_id, upload.digest) as work:
        if work is None:
            with db.begin():
                require_access(db, workspace_id, user, Permission.DOCUMENTS_UPLOAD)
                if document := repo.find_content(db, workspace_id, upload.digest):
                    raise duplicate(document)
            raise busy()
        with work.begin():
            document = reserve_document(work, workspace_id, user, upload, recovery_cutoff(settings))

        failure = None
        try:
            storage.put_pdf(document.storage_key, upload.stream, upload.size, upload.digest)
            if not metadata_matches(document, storage.stat(document.storage_key)):
                failure = UPLOAD_MISMATCH
        except StorageError:
            failure = UPLOAD_UNCONFIRMED

        try:
            with work.begin():
                if failure is None:
                    return finalize_upload(work, document, settings)
                document.storage_status = StorageStatus.UPLOAD_FAILED
                document.failure_code = failure
        except SQLAlchemyError:
            raise unavailable(
                UPLOAD_UNCONFIRMED,
                "The upload needs reconciliation. Refresh the library for its status.",
            ) from None
        raise unavailable(
            failure, "The upload could not be confirmed. Refresh the library before retrying."
        )


def authorized_download(db: Session, workspace_id: UUID, document_id: UUID, user: User) -> Document:
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_DOWNLOAD)
        document = require_document(db, workspace_id, document_id)
        if document.storage_status != StorageStatus.UPLOADED:
            raise ApplicationError(
                409, "document_unavailable", "This document is not available for download."
            )
        return document


def check_download(document: Document, metadata: ObjectMetadata | None) -> None:
    if not metadata_matches(document, metadata):
        raise unavailable("download_unavailable", "The stored PDF is unavailable.")


def finish_delete(db: Session, storage: S3Storage, document: Document) -> None:
    try:
        storage.delete(document.storage_key)
        if storage.stat(document.storage_key) is not None:
            raise StorageError("Object removal could not be confirmed")
    except StorageError:
        with db.begin():
            document.storage_status = StorageStatus.DELETE_FAILED
            document.failure_code = DELETE_UNCONFIRMED
        raise unavailable(
            DELETE_UNCONFIRMED, "Deletion could not be confirmed. Retry the deletion."
        ) from None
    try:
        with db.begin():
            db.delete(document)
    except SQLAlchemyError:
        raise unavailable(
            DELETE_UNCONFIRMED, "Deletion needs reconciliation. Retry the deletion."
        ) from None


def delete_document(
    db: Session,
    storage: S3Storage,
    settings: Settings,
    workspace_id: UUID,
    document_id: UUID,
    user: User,
) -> None:
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_DELETE)
        digest = require_document(db, workspace_id, document_id).content_hash
    with operation(db.get_bind(), workspace_id, digest) as work:
        if work is None:
            raise busy()
        with work.begin():
            require_access(work, workspace_id, user, Permission.DOCUMENTS_DELETE, write=True)
            document = document_lock(work, workspace_id, document_id)
            if not document:
                raise ApplicationError(
                    404, "document_not_found", "Document not found in this workspace."
                )
            if document.storage_status == StorageStatus.UPLOADING:
                raise ApplicationError(
                    409, "upload_incomplete", "Resolve the incomplete upload before deleting."
                )
            if (
                document.storage_status == StorageStatus.UPLOAD_FAILED
                and document.failure_code == UPLOAD_UNCONFIRMED
                and document.updated_at > recovery_cutoff(settings)
            ):
                raise ApplicationError(
                    409,
                    "upload_settling",
                    "Wait for storage to settle before deleting this failed upload.",
                )
            prepare_deletion(work, document)
            prepare_chunk_deletion(work, document)
            prepare_embedding_deletion(work, document)
            invalidate_source(work, workspace_id, document_id)
            document.storage_status = StorageStatus.DELETING
            document.failure_code = None
        finish_delete(work, storage, document)


def recovery_cutoff(settings: Settings) -> datetime:
    return datetime.now(UTC) - timedelta(seconds=settings.document_recovery_min_age_seconds)


def reconcile_document(
    engine: Engine,
    storage: S3Storage,
    workspace_id: UUID,
    document_id: UUID,
    digest: str,
    cutoff: datetime,
    settings: Settings,
) -> str:
    with operation(engine, workspace_id, digest) as db:
        if db is None:
            return "active"
        with db.begin():
            document = repo.find(db, workspace_id, document_id)
            if (
                not document
                or document.updated_at > cutoff
                or document.storage_status == StorageStatus.UPLOADED
            ):
                return "skipped"
        metadata = storage.stat(document.storage_key)
        if document.storage_status in {StorageStatus.DELETING, StorageStatus.DELETE_FAILED}:
            if metadata is None:
                with db.begin():
                    db.delete(document)
            else:
                finish_delete(db, storage, document)
            return "removed"

        with db.begin():
            if metadata_matches(document, metadata):
                finalize_upload(db, document, settings)
                return "finalized"
            document.storage_status = StorageStatus.UPLOAD_FAILED
            document.failure_code = UPLOAD_MISSING if metadata is None else UPLOAD_MISMATCH
            return document.failure_code


def incomplete_documents(
    engine: Engine, cutoff: datetime, limit: int, target: UUID | None = None
) -> list[tuple[UUID, UUID, str]]:
    statement = select(Document.workspace_id, Document.id, Document.content_hash).where(
        Document.storage_status != StorageStatus.UPLOADED,
        Document.updated_at <= cutoff,
    )
    if target is None:
        statement = statement.where(
            (Document.storage_status != StorageStatus.UPLOAD_FAILED)
            | (Document.failure_code == UPLOAD_UNCONFIRMED)
        )
    else:
        statement = statement.where(Document.id == target)
    with engine.connect() as connection:
        return [
            (workspace_id, document_id, digest)
            for workspace_id, document_id, digest in connection.execute(
                statement.order_by(Document.updated_at, Document.id).limit(limit)
            )
        ]
