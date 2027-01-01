import logging
import re
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from anyio import WouldBlock
from botocore.exceptions import BotoCoreError
from botocore.response import StreamingBody
from fastapi import APIRouter, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from app.api.auth import CurrentUser
from app.core.exceptions import ApplicationError
from app.core.permissions import Permission
from app.db.session import DatabaseSession
from app.models.documents import StorageStatus
from app.schemas.documents import DocumentPage, DocumentRename, DocumentView
from app.schemas.ingestion import IngestionView
from app.services.documents import lifecycle
from app.services.documents.uploads import pdf_part, validate_pdf
from app.services.ingestion.jobs import document_lock, ingestion_view, queue_document
from app.services.storage import PDF_TYPE, S3Storage, StorageError
from app.services.workspaces import require_access

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspaces/{workspace_id}/documents", tags=["documents"])


def authorize_upload(db: DatabaseSession, workspace_id: UUID, user: CurrentUser) -> None:
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_UPLOAD)


@router.post(
    "",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                        },
                    },
                }
            },
        }
    },
)
async def upload(
    workspace_id: UUID, request: Request, db: DatabaseSession, user: CurrentUser
) -> DocumentView:
    await run_in_threadpool(authorize_upload, db, workspace_id, user)
    limiter = request.app.state.document_uploads
    try:
        limiter.acquire_nowait()
    except WouldBlock:
        raise ApplicationError(429, "upload_busy", "Uploads are busy. Try again shortly.") from None
    try:
        settings = request.app.state.settings
        async with pdf_part(request, settings) as file:
            checked = await run_in_threadpool(validate_pdf, file, settings)
            return await run_in_threadpool(
                lifecycle.upload_document,
                db,
                request.app.state.storage,
                settings,
                workspace_id,
                user,
                checked,
            )
    finally:
        limiter.release()


@router.get("")
def list_documents(
    workspace_id: UUID,
    db: DatabaseSession,
    user: CurrentUser,
    page: Annotated[int, Query(ge=1, le=10000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    q: Annotated[str | None, Query(max_length=255)] = None,
    storage_status: StorageStatus | None = None,
) -> DocumentPage:
    return lifecycle.list_documents(
        db, workspace_id, user, page, page_size, q.strip() if q else None, storage_status
    )


@router.get("/{document_id}")
def document(
    workspace_id: UUID, document_id: UUID, db: DatabaseSession, user: CurrentUser
) -> DocumentView:
    return lifecycle.get_document(db, workspace_id, document_id, user)


@router.patch("/{document_id}")
def rename(
    workspace_id: UUID,
    document_id: UUID,
    body: DocumentRename,
    db: DatabaseSession,
    user: CurrentUser,
) -> DocumentView:
    return lifecycle.rename_document(db, workspace_id, document_id, user, body.name)


@router.delete("/{document_id}", status_code=204)
def delete(
    workspace_id: UUID, document_id: UUID, request: Request, db: DatabaseSession, user: CurrentUser
) -> Response:
    lifecycle.delete_document(
        db, request.app.state.storage, request.app.state.settings, workspace_id, document_id, user
    )
    return Response(status_code=204)


class DownloadResponse(StreamingResponse):
    def __init__(
        self,
        body: StreamingBody,
        chunk_size: int,
        headers: dict[str, str],
        request_id: str,
        *,
        status_code: int = 200,
    ):
        self.download_body = body

        def chunks():
            try:
                yield from body.iter_chunks(chunk_size)
            except (BotoCoreError, OSError):
                logger.warning(
                    "Document transfer interrupted", extra={"fields": {"request_id": request_id}}
                )
                raise RuntimeError("Document transfer interrupted") from None

        super().__init__(chunks(), media_type=PDF_TYPE, headers=headers, status_code=status_code)

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.download_body.close()


@router.get("/{document_id}/download", response_class=StreamingResponse)
@router.head("/{document_id}/download", include_in_schema=False)
def download(
    workspace_id: UUID, document_id: UUID, request: Request, db: DatabaseSession, user: CurrentUser
) -> Response:
    document = lifecycle.authorized_download(db, workspace_id, document_id, user)
    storage: S3Storage = request.app.state.storage
    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Length": str(document.size_bytes),
        "Content-Disposition": f'attachment; filename="document.pdf"; '
        f"filename*=UTF-8''{quote(document.original_filename, safe='')}",
    }
    try:
        if request.method == "HEAD":
            lifecycle.check_download(document, storage.stat(document.storage_key))
            return Response(media_type=PDF_TYPE, headers=headers)
        metadata, body = storage.download(document.storage_key)
    except StorageError:
        raise lifecycle.unavailable(
            "download_unavailable", "The stored PDF is unavailable."
        ) from None

    try:
        lifecycle.check_download(document, metadata)
    except ApplicationError:
        body.close()
        raise
    return DownloadResponse(
        body,
        request.app.state.settings.document_upload_chunk_size,
        headers,
        request.state.request_id,
    )


def byte_range(value: str, size: int) -> tuple[int, int] | None:
    match = re.fullmatch(r"bytes=([0-9]{0,19})-([0-9]{0,19})", value, re.IGNORECASE)
    if not match or not size:
        return None
    first, last = match.groups()
    if not first:
        suffix = int(last or 0)
        return (max(0, size - suffix), size - 1) if suffix else None
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    return (start, end) if start <= end else None


@router.get("/{document_id}/content", response_class=StreamingResponse)
@router.head("/{document_id}/content", include_in_schema=False)
def content(
    workspace_id: UUID, document_id: UUID, request: Request, db: DatabaseSession, user: CurrentUser
) -> Response:
    document = lifecycle.authorized_download(db, workspace_id, document_id, user)
    storage: S3Storage = request.app.state.storage
    size = document.size_bytes
    etag = f'"{document.content_hash}"'
    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
        "Accept-Ranges": "bytes",
        "ETag": etag,
    }
    log_fields = {"request_id": request.state.request_id, "document_id": str(document_id)}
    try:
        original = storage.stat(document.storage_key)
        lifecycle.check_download(document, original)
        if request.method == "HEAD":
            return Response(media_type=PDF_TYPE, headers=headers | {"Content-Length": str(size)})
        ranges = request.headers.getlist("range")
        if ranges and request.headers.get("if-range", etag) == etag:
            bounds = byte_range(ranges[0], size) if len(ranges) == 1 else None
            if bounds is None:
                logger.info("PDF range rejected", extra={"fields": log_fields})
                return Response(
                    status_code=416, headers=headers | {"Content-Range": f"bytes */{size}"}
                )
            start, end = bounds
            length = end - start + 1
            declared_range = f"bytes {start}-{end}/{size}"
            metadata, received_range, body = storage.download_range(
                document.storage_key, start, end
            )
            if (
                received_range != declared_range
                or metadata.size != length
                or metadata.content_type != PDF_TYPE
                or metadata.content_hash != document.content_hash
            ):
                body.close()
                raise StorageError("Range response could not be verified")
            logger.info("PDF range opened", extra={"fields": log_fields | {"bytes": length}})
            headers |= {"Content-Length": str(length), "Content-Range": declared_range}
            status = 206
        else:
            metadata, body = storage.download(document.storage_key)
            try:
                lifecycle.check_download(document, metadata)
            except ApplicationError:
                body.close()
                raise
            headers["Content-Length"] = str(size)
            status = 200
    except StorageError:
        raise lifecycle.unavailable(
            "download_unavailable", "The stored PDF is unavailable."
        ) from None

    return DownloadResponse(
        body,
        request.app.state.settings.document_upload_chunk_size,
        headers,
        request.state.request_id,
        status_code=status,
    )


@router.get("/{document_id}/ingestion")
def ingestion_status(
    workspace_id: UUID, document_id: UUID, db: DatabaseSession, user: CurrentUser
) -> IngestionView:
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_READ)
        return ingestion_view(db, workspace_id, document_id)


@router.post("/{document_id}/reprocess", status_code=202)
def reprocess(
    workspace_id: UUID, document_id: UUID, request: Request, db: DatabaseSession, user: CurrentUser
) -> IngestionView:
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_REPROCESS, write=True)
        current = document_lock(db, workspace_id, document_id)
        if current is None:
            raise ApplicationError(
                404, "document_not_found", "Document not found in this workspace."
            )
        queue_document(db, current, request.app.state.settings, user.id)
        return ingestion_view(db, workspace_id, document_id)
