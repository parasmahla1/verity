from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.chunking.types import STRATEGIES
from app.core.config import Settings
from app.embedding.profile import BGE
from app.models.chunks import ChunkSet, ChunkStatus
from app.models.documents import Document, StorageStatus
from app.models.embeddings import ChunkEmbedding, EmbeddingSet
from app.models.ingestion import ParsedDocument
from app.services.chunking.jobs import enqueue, native_defaults
from app.services.embeddings.jobs import enqueue as enqueue_embedding


def backfill(
    db: Session,
    settings: Settings,
    limit: int,
    *,
    retry: bool = False,
) -> tuple[int, int]:
    if not settings.embedding_enabled:
        return 0, 0
    configs = [native_defaults(settings, strategy) for strategy in STRATEGIES]
    requested = []
    for config in configs:
        set_id = (
            select(ChunkSet.id)
            .where(
                ChunkSet.parsed_document_id == ParsedDocument.id,
                ChunkSet.configuration_hash == config.fingerprint,
            )
            .correlate(ParsedDocument)
            .scalar_subquery()
        )
        states = (ChunkStatus.COMPLETED, ChunkStatus.FAILED) if retry else (ChunkStatus.COMPLETED,)
        needs_embedding = (
            ~select(EmbeddingSet.id)
            .where(
                EmbeddingSet.chunk_set_id == set_id,
                EmbeddingSet.profile_id == BGE.id,
                EmbeddingSet.status != "failed" if retry else True,
            )
            .exists()
        )
        requested.append(
            or_(
                set_id.is_(None),
                select(ChunkSet.id)
                .where(ChunkSet.id == set_id, ChunkSet.status.in_(states))
                .exists()
                & needs_embedding,
            )
        )
    with db.begin():
        active = list(
            db.scalars(
                select(ParsedDocument)
                .join(
                    Document,
                    and_(
                        Document.id == ParsedDocument.document_id,
                        Document.workspace_id == ParsedDocument.workspace_id,
                    ),
                )
                .where(Document.storage_status == StorageStatus.UPLOADED, or_(*requested))
                .order_by(Document.id)
                .limit(limit)
                .with_for_update(of=Document, skip_locked=True)
            )
        )
        queued = embedded = 0
        for parsed in active:
            for config in configs:
                queued += enqueue(db, parsed, settings, config, retry_failed=retry)
                row = db.get(ChunkSet, config.set_id(parsed.id))
                if row is not None:
                    embedded += enqueue_embedding(db, row, settings, retry=retry)
        return queued, embedded


def inconsistencies(db: Session, limit: int) -> list[UUID]:
    count = (
        select(func.count())
        .select_from(ChunkEmbedding)
        .where(
            ChunkEmbedding.embedding_set_id == EmbeddingSet.id,
        )
        .scalar_subquery()
    )
    with db.begin():
        return list(
            db.scalars(
                select(EmbeddingSet.id)
                .where(
                    EmbeddingSet.status == "completed",
                    count != EmbeddingSet.expected_chunk_count,
                )
                .order_by(EmbeddingSet.id)
                .limit(limit)
            )
        )
