from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import and_, select, true
from sqlalchemy.orm import Session

from app.api.auth import CurrentUser
from app.chunking.types import STRATEGIES, ChunkingConfig
from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.core.permissions import Permission
from app.db.session import DatabaseSession
from app.models.chunks import ChunkSet, ChunkStatus, DocumentChunk
from app.models.documents import Document, StorageStatus
from app.models.ingestion import ParsedDocument
from app.schemas.chunks import ChunkingView, ChunkPage, ChunkSetPage, ChunkSetView, ChunkView
from app.services.chunking.jobs import FAILURES, defaults, enqueue_defaults
from app.services.ingestion.jobs import document_lock
from app.services.workspaces import require_access

router = APIRouter(prefix="/workspaces/{workspace_id}/documents/{document_id}", tags=["chunks"])
Page = Annotated[int, Query(ge=1, le=10000)]
PageSize = Annotated[int, Query(ge=1, le=25)]


def scope(workspace_id: UUID, document_id: UUID):
    return and_(Document.workspace_id == workspace_id, Document.id == document_id)


def active_parse():
    return and_(
        Document.id == ParsedDocument.document_id,
        Document.workspace_id == ParsedDocument.workspace_id,
        Document.storage_status == StorageStatus.UPLOADED,
    )


def not_found() -> ApplicationError:
    return ApplicationError(404, "document_not_found", "Document not found in this workspace.")


def summary(config: ChunkingConfig, row: ChunkSet | None) -> ChunkSetView:
    result = ChunkSetView(
        strategy=config.strategy,
        status="missing",
        configuration_hash=config.fingerprint,
        strategy_version=config.strategy_version,
        tokenizer_name=config.tokenizer_name,
        tokenizer_version=config.tokenizer_version,
    )
    if row is None:
        return result
    return result.model_copy(
        update={
            "id": row.id,
            "status": row.status,
            "chunk_count": row.chunk_count,
            "total_token_count": row.total_token_count,
            "max_token_count": row.max_token_count,
            "average_token_count": round(row.total_token_count / row.chunk_count, 2)
            if row.chunk_count
            else 0,
            "attempt_count": row.attempt_count,
            "started_at": row.started_at,
            "completed_at": row.completed_at,
            "available_at": row.available_at,
            "failure_code": row.failure_code,
            "failure_message": FAILURES.get(row.failure_code),
        }
    )


def status(db: Session, settings: Settings, workspace_id: UUID, document_id: UUID) -> ChunkingView:
    configs = [defaults(settings, strategy) for strategy in STRATEGIES]
    rows = db.execute(
        select(ParsedDocument.id, ChunkSet)
        .select_from(Document)
        .outerjoin(ParsedDocument, active_parse())
        .outerjoin(
            ChunkSet,
            and_(
                ChunkSet.parsed_document_id == ParsedDocument.id,
                ChunkSet.configuration_hash.in_([config.fingerprint for config in configs]),
            ),
        )
        .where(scope(workspace_id, document_id))
    ).all()
    if not rows:
        raise not_found()
    parsed_id = rows[0][0]
    existing = {row.configuration_hash: row for _, row in rows if row is not None}
    return ChunkingView(
        parsed_document_id=parsed_id,
        strategies=[summary(config, existing.get(config.fingerprint)) for config in configs],
    )


@router.get("/chunking")
def chunking_status(
    workspace_id: UUID,
    document_id: UUID,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> ChunkingView:
    response.headers["Cache-Control"] = "private, no-store"
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_READ)
        return status(db, request.app.state.settings, workspace_id, document_id)


@router.get("/chunk-sets")
def chunk_sets(
    workspace_id: UUID,
    document_id: UUID,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
    page: Page = 1,
    page_size: PageSize = 20,
) -> ChunkSetPage:
    response.headers["Cache-Control"] = "private, no-store"
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_READ)
        # The lateral join keeps the active parse ID available even for an empty page.
        matching = (
            select(ChunkSet.id)
            .where(
                ChunkSet.parsed_document_id == ParsedDocument.id,
            )
            .order_by(ChunkSet.strategy, ChunkSet.id)
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
            .correlate(ParsedDocument)
            .lateral()
        )
        rows = db.execute(
            select(ParsedDocument.id, ChunkSet)
            .select_from(Document)
            .outerjoin(ParsedDocument, active_parse())
            .outerjoin(matching, true())
            .outerjoin(ChunkSet, ChunkSet.id == matching.c.id)
            .where(scope(workspace_id, document_id))
            .order_by(ChunkSet.strategy, ChunkSet.id)
        ).all()
        if not rows:
            raise not_found()
        items = [
            summary(ChunkingConfig.model_validate(row.configuration), row)
            for _, row in rows[:page_size]
            if row is not None
        ]
        return ChunkSetPage(
            parsed_document_id=rows[0][0], page=page, items=items, has_next=len(rows) > page_size
        )


@router.get("/chunk-sets/{chunk_set_id}/chunks")
def inspect_chunks(
    workspace_id: UUID,
    document_id: UUID,
    chunk_set_id: UUID,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
    page: Page = 1,
    page_size: PageSize = 10,
) -> ChunkPage:
    response.headers["Cache-Control"] = "private, no-store"
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_READ)
        offset = (page - 1) * page_size
        rows = db.execute(
            select(ChunkSet, DocumentChunk)
            .select_from(Document)
            .join(ParsedDocument, active_parse())
            .join(ChunkSet, ChunkSet.parsed_document_id == ParsedDocument.id)
            .outerjoin(
                DocumentChunk,
                and_(
                    DocumentChunk.chunk_set_id == ChunkSet.id,
                    DocumentChunk.ordinal > offset,
                    DocumentChunk.ordinal <= offset + page_size,
                    ChunkSet.status == ChunkStatus.COMPLETED,
                ),
            )
            .where(scope(workspace_id, document_id), ChunkSet.id == chunk_set_id)
            .order_by(DocumentChunk.ordinal)
        ).all()
        if not rows:
            raise ApplicationError(
                404, "chunk_set_not_found", "Chunk set not found for this document."
            )
        row = rows[0][0]
        if row.status != ChunkStatus.COMPLETED:
            raise ApplicationError(
                409, "chunk_set_incomplete", "Chunk generation has not completed."
            )
        return ChunkPage(
            parsed_document_id=row.parsed_document_id,
            chunk_set_id=row.id,
            items=[ChunkView.model_validate(chunk) for _, chunk in rows if chunk is not None],
            page=page,
            page_size=page_size,
            total=row.chunk_count,
        )


@router.post("/chunking/reprocess", status_code=202)
def regenerate(
    workspace_id: UUID,
    document_id: UUID,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> ChunkingView:
    response.headers["Cache-Control"] = "private, no-store"
    settings = request.app.state.settings
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_REPROCESS, write=True)
        document = document_lock(db, workspace_id, document_id)
        if document is None:
            raise not_found()
        parsed = db.scalar(
            select(ParsedDocument)
            .join(Document, active_parse())
            .where(scope(workspace_id, document_id))
        )
        if parsed is None:
            raise ApplicationError(409, "parse_required", "An uploaded, parsed PDF is required.")
        enqueue_defaults(db, parsed, settings, retry_failed=True)
        return status(db, settings, workspace_id, document_id)
