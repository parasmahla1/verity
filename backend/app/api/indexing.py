from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.api.auth import CurrentUser
from app.api.chunks import active_parse, not_found, scope
from app.chunking.types import STRATEGIES, ChunkingConfig, Strategy
from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.core.permissions import Permission
from app.db.session import DatabaseSession
from app.embedding.profile import BGE, Profile
from app.models.chunks import ChunkSet, ChunkStatus
from app.models.documents import Document
from app.models.embeddings import EmbeddingProfile, EmbeddingSet
from app.models.ingestion import ParsedDocument
from app.services.chunking.jobs import enqueue_native, native_defaults
from app.services.embeddings.jobs import FAILURES, enqueue
from app.services.ingestion.jobs import document_lock
from app.services.workspaces import require_access

router = APIRouter(prefix="/workspaces/{workspace_id}/documents/{document_id}", tags=["indexing"])


class IndexSetView(BaseModel):
    id: UUID | None
    strategy: Strategy
    chunk_set_id: UUID | None
    chunk_configuration_hash: str
    profile_hash: str
    model: str
    revision: str
    dimensions: int
    chunk_status: str
    status: Literal[
        "waiting", "missing", "pending", "processing", "retry_wait", "completed", "failed"
    ]
    expected_chunk_count: int
    embedded_chunk_count: int
    cache_hit_count: int
    computed_count: int
    started_at: datetime | None
    completed_at: datetime | None
    failure_code: str | None
    failure_message: str | None
    metrics: dict | None


class IndexingView(BaseModel):
    parsed_document_id: UUID | None
    enabled: bool
    indexed: bool
    strategies: list[IndexSetView]


class IndexSetPage(BaseModel):
    items: list[IndexSetView]
    page: int
    has_next: bool


def summary(
    config: ChunkingConfig,
    chunk: ChunkSet | None,
    row: EmbeddingSet | None,
    profile: Profile = BGE,
) -> IndexSetView:
    return IndexSetView(
        id=row.id if row else None,
        strategy=config.strategy,
        chunk_set_id=chunk.id if chunk else None,
        chunk_configuration_hash=config.fingerprint,
        profile_hash=profile.fingerprint,
        model=profile.model,
        revision=profile.revision,
        dimensions=profile.dimensions,
        chunk_status=chunk.status if chunk else "missing",
        status=row.status
        if row
        else ("missing" if chunk and chunk.status == ChunkStatus.COMPLETED else "waiting"),
        expected_chunk_count=chunk.chunk_count if chunk else 0,
        embedded_chunk_count=row.expected_chunk_count if row and row.status == "completed" else 0,
        cache_hit_count=row.cache_hit_count if row else 0,
        computed_count=row.computed_count if row else 0,
        started_at=row.started_at if row else None,
        completed_at=row.completed_at if row else None,
        failure_code=row.failure_code if row else None,
        failure_message=FAILURES.get(row.failure_code) if row else None,
        metrics=row.metrics if row else None,
    )


def status(db: Session, settings: Settings, workspace_id: UUID, document_id: UUID) -> IndexingView:
    configs = [native_defaults(settings, strategy) for strategy in STRATEGIES]
    rows = db.execute(
        select(ParsedDocument.id, ChunkSet, EmbeddingSet)
        .select_from(Document)
        .outerjoin(ParsedDocument, active_parse())
        .outerjoin(
            ChunkSet,
            and_(
                ChunkSet.parsed_document_id == ParsedDocument.id,
                ChunkSet.configuration_hash.in_([config.fingerprint for config in configs]),
            ),
        )
        .outerjoin(
            EmbeddingSet,
            and_(
                EmbeddingSet.chunk_set_id == ChunkSet.id,
                EmbeddingSet.profile_id == BGE.id,
            ),
        )
        .where(scope(workspace_id, document_id))
    ).all()
    if not rows:
        raise not_found()
    sets = {chunk.configuration_hash: (chunk, embedding) for _, chunk, embedding in rows if chunk}
    strategies = [
        summary(config, *sets.get(config.fingerprint, (None, None))) for config in configs
    ]
    return IndexingView(
        parsed_document_id=rows[0][0],
        enabled=settings.embedding_enabled,
        indexed=all(item.status == "completed" for item in strategies),
        strategies=strategies,
    )


@router.get("/indexing")
def indexing(
    workspace_id: UUID,
    document_id: UUID,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> IndexingView:
    response.headers["Cache-Control"] = "private, no-store"
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_READ)
        return status(db, request.app.state.settings, workspace_id, document_id)


@router.get("/embedding-sets")
def embedding_sets(
    workspace_id: UUID,
    document_id: UUID,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
    page: Annotated[int, Query(ge=1, le=10000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=25)] = 10,
) -> IndexSetPage:
    response.headers["Cache-Control"] = "private, no-store"
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_READ)
        if not db.scalar(select(Document.id).where(scope(workspace_id, document_id))):
            raise not_found()
        rows = db.execute(
            select(ChunkSet, EmbeddingSet, EmbeddingProfile.configuration)
            .select_from(Document)
            .join(ParsedDocument, active_parse())
            .join(ChunkSet, ChunkSet.parsed_document_id == ParsedDocument.id)
            .join(EmbeddingSet, EmbeddingSet.chunk_set_id == ChunkSet.id)
            .join(EmbeddingProfile, EmbeddingProfile.id == EmbeddingSet.profile_id)
            .where(scope(workspace_id, document_id))
            .order_by(EmbeddingSet.created_at, EmbeddingSet.id)
            .offset((page - 1) * page_size)
            .limit(page_size + 1)
        ).all()
        return IndexSetPage(
            page=page,
            has_next=len(rows) > page_size,
            items=[
                summary(
                    ChunkingConfig.model_validate(chunk.configuration),
                    chunk,
                    row,
                    Profile.model_validate(profile),
                )
                for chunk, row, profile in rows[:page_size]
            ],
        )


@router.post("/indexing/reprocess", status_code=202)
def retry(
    workspace_id: UUID,
    document_id: UUID,
    request: Request,
    response: Response,
    db: DatabaseSession,
    user: CurrentUser,
) -> IndexingView:
    response.headers["Cache-Control"] = "private, no-store"
    settings = request.app.state.settings
    with db.begin():
        require_access(db, workspace_id, user, Permission.DOCUMENTS_REPROCESS, write=True)
        if document_lock(db, workspace_id, document_id) is None:
            raise not_found()
        parsed = db.scalar(
            select(ParsedDocument)
            .join(Document, active_parse())
            .where(scope(workspace_id, document_id))
        )
        if parsed is None:
            raise ApplicationError(409, "parse_required", "An uploaded, parsed PDF is required.")
        if not settings.embedding_enabled:
            raise ApplicationError(409, "indexing_disabled", "Local indexing is disabled.")
        enqueue_native(db, parsed, settings, retry_failed=True)
        for strategy in STRATEGIES:
            chunk = db.get(ChunkSet, native_defaults(settings, strategy).set_id(parsed.id))
            if chunk:
                enqueue(db, chunk, settings, retry=True)
        return status(db, settings, workspace_id, document_id)
