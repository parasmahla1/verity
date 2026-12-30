import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from json import dumps
from random import uniform
from uuid import UUID, uuid4

from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.chunking.types import STRATEGIES, Chunk, ChunkingConfig, ChunkingLimit, Strategy
from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.embedding.profile import TOKENIZER, TOKENIZER_HASH, TOKENIZERS_VERSION
from app.models.chunks import ChunkSet, ChunkStatus, DocumentChunk
from app.models.documents import Document, StorageStatus
from app.models.ingestion import ParsedDocument
from app.services.embeddings.jobs import enqueue as enqueue_embedding

logger = logging.getLogger(__name__)
MAX_OUTPUT_BYTES = 32 * 1024 * 1024
FAILURES = {
    "worker_interrupted": "Chunk generation was interrupted.",
    "database_unavailable": "The chunk set could not be saved temporarily.",
    "tokenizer_unavailable": "The configured local tokenizer is unavailable.",
    "resource_limit": "This representation exceeds a chunk generation limit.",
    "invalid_output": "The generated chunks could not be validated.",
    "document_deleting": "Chunk generation stopped for document deletion.",
}


def defaults(settings: Settings, strategy: Strategy) -> ChunkingConfig:
    return ChunkingConfig(
        strategy=strategy,
        target_chunk_tokens=settings.chunk_target_tokens,
        max_chunk_tokens=settings.chunk_max_tokens,
        overlap_tokens=settings.chunk_overlap_tokens,
        minimum_preferred_chunk_tokens=settings.chunk_min_preferred_tokens,
        include_heading_context=strategy == "structure" and settings.chunk_include_heading_context,
    )


def native_defaults(settings: Settings, strategy: Strategy) -> ChunkingConfig:
    budget = settings.embedding_chunk_tokens
    return ChunkingConfig(
        strategy=strategy,
        tokenizer_name=TOKENIZER,
        tokenizer_version=TOKENIZERS_VERSION,
        vocabulary_sha256=TOKENIZER_HASH,
        target_chunk_tokens=budget,
        max_chunk_tokens=budget,
        overlap_tokens=min(64, budget // 2),
        minimum_preferred_chunk_tokens=64,
        include_heading_context=strategy == "structure" and settings.chunk_include_heading_context,
    )


def enqueue_native(
    db: Session, parsed: ParsedDocument, settings: Settings, *, retry_failed: bool = False
) -> int:
    if not settings.embedding_enabled:
        return 0
    return sum(
        enqueue(
            db, parsed, settings, native_defaults(settings, strategy), retry_failed=retry_failed
        )
        for strategy in STRATEGIES
    )


def log_event(event: str, row: ChunkSet, **fields) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "workspace_id": str(row.workspace_id),
                "document_id": str(row.document_id),
                "chunk_set_id": str(row.id),
                "strategy": row.strategy,
                "attempt": row.attempt_count,
                **fields,
            }
        },
    )


def enqueue(
    db: Session,
    parsed: ParsedDocument,
    settings: Settings,
    config: ChunkingConfig,
    *,
    retry_failed: bool = False,
) -> bool:
    now = datetime.now(UTC)
    values = {
        "status": ChunkStatus.PENDING,
        "available_at": now,
        "dispatch_after": now,
        "attempt_count": 0,
        "max_attempts": settings.chunk_max_attempts,
    }
    statement = pg_insert(ChunkSet).values(
        id=config.set_id(parsed.id),
        workspace_id=parsed.workspace_id,
        document_id=parsed.document_id,
        parsed_document_id=parsed.id,
        strategy=config.strategy,
        configuration=config.model_dump(mode="json"),
        configuration_hash=config.fingerprint,
        **values,
    )
    if retry_failed:
        statement = statement.on_conflict_do_update(
            constraint="uq_chunk_set_config",
            set_={
                **values,
                "started_at": None,
                "completed_at": None,
                "failure_code": None,
                "updated_at": now,
            },
            where=ChunkSet.status == ChunkStatus.FAILED,
        )
    else:
        statement = statement.on_conflict_do_nothing(constraint="uq_chunk_set_config")
    row = db.scalar(statement.returning(ChunkSet).execution_options(populate_existing=True))
    if row is not None:
        log_event("Chunk set queued", row)
    return row is not None


def enqueue_defaults(
    db: Session, parsed: ParsedDocument, settings: Settings, *, retry_failed: bool = False
) -> int:
    return sum(
        enqueue(db, parsed, settings, defaults(settings, strategy), retry_failed=retry_failed)
        for strategy in STRATEGIES
    )


def prepare_deletion(db: Session, document: Document) -> None:
    queued = list(
        db.scalars(
            select(ChunkSet)
            .where(
                ChunkSet.workspace_id == document.workspace_id,
                ChunkSet.document_id == document.id,
                ChunkSet.status.in_(
                    (ChunkStatus.PENDING, ChunkStatus.PROCESSING, ChunkStatus.RETRY_WAIT)
                ),
            )
            .with_for_update()
        )
    )
    if any(row.status == ChunkStatus.PROCESSING for row in queued):
        raise ApplicationError(
            409, "chunking_running", "Wait for chunk generation to finish before deleting."
        )
    for row in queued:
        row.status = ChunkStatus.FAILED
        row.failure_code = "document_deleting"
        row.completed_at = datetime.now(UTC)


@dataclass(frozen=True)
class Claim:
    id: UUID
    parsed_id: UUID
    workspace_id: UUID
    document_id: UUID
    token: UUID
    configuration: ChunkingConfig


def lock_set(db: Session, set_id: UUID) -> tuple[Document, ChunkSet] | None:
    scope = db.execute(
        select(ChunkSet.workspace_id, ChunkSet.document_id).where(ChunkSet.id == set_id)
    ).one_or_none()
    if scope is None:
        return None
    document = db.scalar(
        select(Document)
        .where(
            Document.workspace_id == scope.workspace_id,
            Document.id == scope.document_id,
        )
        .with_for_update()
    )
    if document is None or document.storage_status != StorageStatus.UPLOADED:
        return None
    row = db.scalar(
        select(ChunkSet)
        .where(
            ChunkSet.id == set_id,
            ChunkSet.workspace_id == document.workspace_id,
            ChunkSet.document_id == document.id,
        )
        .with_for_update()
    )
    return (document, row) if row is not None else None


def claim_set(db: Session, settings: Settings, set_id: UUID) -> Claim | None:
    with db.begin():
        locked = lock_set(db, set_id)
        if locked is None:
            return None
        document, row = locked
        now = datetime.now(UTC)
        if (
            row.status not in {ChunkStatus.PENDING, ChunkStatus.RETRY_WAIT}
            or row.available_at > now
            or row.attempt_count >= row.max_attempts
        ):
            return None
        row.claim_token = uuid4()
        row.lease_expires_at = now + timedelta(seconds=settings.chunk_execution_lease_seconds)
        row.attempt_count += 1
        row.status = ChunkStatus.PROCESSING
        row.started_at = row.started_at or now
        log_event("Chunk set claimed", row)
        return Claim(
            row.id,
            row.parsed_document_id,
            document.workspace_id,
            document.id,
            row.claim_token,
            ChunkingConfig.model_validate(row.configuration),
        )


def owns(row: ChunkSet, claim: Claim) -> bool:
    return (
        row.parsed_document_id == claim.parsed_id
        and row.workspace_id == claim.workspace_id
        and row.document_id == claim.document_id
        and row.status == ChunkStatus.PROCESSING
        and row.claim_token == claim.token
        and row.lease_expires_at is not None
        and row.lease_expires_at > datetime.now(UTC)
    )


def set_failure(row: ChunkSet, settings: Settings, code: str, *, retryable: bool) -> None:
    now = datetime.now(UTC)
    row.claim_token = row.lease_expires_at = None
    row.failure_code = code
    if retryable and row.attempt_count < row.max_attempts:
        delay = min(600, settings.chunk_retry_base_seconds * 2 ** (row.attempt_count - 1))
        row.status = ChunkStatus.RETRY_WAIT
        row.available_at = row.dispatch_after = now + timedelta(
            seconds=delay + uniform(0, delay / 4)
        )
    else:
        row.status = ChunkStatus.FAILED
        row.completed_at = now
    log_event("Chunk attempt failed", row, status=row.status, failure_code=code)


def fail(db: Session, settings: Settings, claim: Claim, code: str, *, retryable: bool) -> bool:
    with db.begin():
        locked = lock_set(db, claim.id)
        if not locked or not owns(locked[1], claim):
            return False
        set_failure(locked[1], settings, code, retryable=retryable)
        return True


def recover(db: Session, settings: Settings, limit: int) -> int:
    now = datetime.now(UTC)
    with db.begin():
        expired = list(
            db.scalars(
                select(ChunkSet.id)
                .where(
                    ChunkSet.status == ChunkStatus.PROCESSING,
                    ChunkSet.lease_expires_at <= now,
                )
                .order_by(ChunkSet.lease_expires_at, ChunkSet.id)
                .limit(limit)
            )
        )
    recovered = 0
    for set_id in expired:
        with db.begin():
            locked = lock_set(db, set_id)
            if not locked:
                continue
            _, row = locked
            if row.status == ChunkStatus.PROCESSING and row.lease_expires_at <= now:
                set_failure(row, settings, "worker_interrupted", retryable=True)
                recovered += 1
    return recovered


def rows_for(claim: Claim, chunks: list[Chunk]) -> list[dict]:
    result = []
    size = 0
    now = datetime.now(UTC)
    for chunk in chunks:
        row = {
            "id": chunk.id,
            "chunk_set_id": claim.id,
            "ordinal": chunk.ordinal,
            "text": chunk.text,
            "token_count": chunk.token_count,
            "character_count": len(chunk.text),
            "page_numbers": chunk.page_numbers,
            "page_start": chunk.page_numbers[0] if chunk.page_numbers else None,
            "page_end": chunk.page_numbers[-1] if chunk.page_numbers else None,
            "section_path": chunk.section_path,
            "element_types": chunk.element_types,
            "source_segments": [asdict(part) for part in chunk.source_segments],
            "mapping_quality": chunk.mapping_quality,
            "content_hash": chunk.content_hash,
            "details": chunk.metadata,
            "created_at": now,
        }
        size += len(dumps(row, default=str).encode())
        if size > MAX_OUTPUT_BYTES:
            raise ChunkingLimit("The generated chunk set exceeds its storage budget.")
        result.append(row)
    return result


def publish(
    db: Session, settings: Settings, claim: Claim, rows: list[dict], analysis: dict
) -> bool:
    with db.begin():
        locked = lock_set(db, claim.id)
        if not locked or not owns(locked[1], claim):
            return False
        _, row = locked
        db.execute(insert(DocumentChunk), rows)
        if not owns(row, claim):
            db.rollback()
            return False
        row.status = ChunkStatus.COMPLETED
        row.claim_token = row.lease_expires_at = None
        row.failure_code = None
        row.completed_at = datetime.now(UTC)
        row.chunk_count = analysis["chunk_count"]
        row.total_token_count = analysis["total_tokens"]
        row.max_token_count = analysis["maximum_tokens"]
        row.analysis = analysis
        enqueue_embedding(db, row, settings)
    log_event("Chunk set committed", row, chunk_count=row.chunk_count)
    return True
