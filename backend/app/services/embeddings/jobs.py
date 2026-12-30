import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from random import uniform
from uuid import UUID, uuid4, uuid5

from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.embedding.profile import BGE, TOKENIZER, TOKENIZER_HASH
from app.models.chunks import ChunkSet, ChunkStatus
from app.models.documents import Document, StorageStatus
from app.models.embeddings import ChunkEmbedding, EmbeddingProfile, EmbeddingSet

logger = logging.getLogger(__name__)
TASK_NAME = "verity.embed_chunks"
QUEUE = "embeddings"

FAILURES = {
    "model_unavailable": "The pinned embedding model is unavailable.",
    "input_too_long": "A chunk exceeds the model input limit. Regenerate compatible chunks.",
    "invalid_output": "The generated vectors could not be validated.",
    "resource_limit": "The embedding operation exceeded its resource limits.",
    "worker_interrupted": "The embedding worker was interrupted.",
    "database_unavailable": "The embedding set could not be saved temporarily.",
    "document_deleting": "Indexing stopped for document deletion.",
}


def eligible(chunk_set: ChunkSet) -> bool:
    config = chunk_set.configuration
    return (
        chunk_set.status == ChunkStatus.COMPLETED
        and config.get("tokenizer_name") == TOKENIZER
        and config.get("vocabulary_sha256") == TOKENIZER_HASH
    )


def log_event(event: str, row: EmbeddingSet, **fields) -> None:
    logger.info(
        event,
        extra={
            "fields": {
                "workspace_id": str(row.workspace_id),
                "document_id": str(row.document_id),
                "chunk_set_id": str(row.chunk_set_id),
                "embedding_set_id": str(row.id),
                "embedding_profile_id": str(row.profile_id),
                "attempt": row.attempt_count,
                **fields,
            }
        },
    )


def enqueue(db: Session, chunk_set: ChunkSet, settings: Settings, *, retry: bool = False) -> bool:
    if not settings.embedding_enabled or not eligible(chunk_set):
        return False
    db.execute(
        pg_insert(EmbeddingProfile)
        .values(
            id=BGE.id,
            configuration_hash=BGE.fingerprint,
            configuration=BGE.model_dump(mode="json"),
        )
        .on_conflict_do_nothing(index_elements=[EmbeddingProfile.id])
    )
    now = datetime.now(UTC)
    pending = {
        "status": "pending",
        "attempt_count": 0,
        "available_at": now,
        "dispatch_after": now,
        "max_attempts": settings.embedding_max_attempts,
    }
    statement = pg_insert(EmbeddingSet).values(
        id=uuid5(chunk_set.id, BGE.fingerprint),
        workspace_id=chunk_set.workspace_id,
        document_id=chunk_set.document_id,
        chunk_set_id=chunk_set.id,
        profile_id=BGE.id,
        expected_chunk_count=chunk_set.chunk_count,
        **pending,
    )
    if retry:
        statement = statement.on_conflict_do_update(
            constraint="uq_embedding_set_profile",
            where=EmbeddingSet.status == "failed",
            set_={
                **pending,
                "completed_at": None,
                "started_at": None,
                "failure_code": None,
                "updated_at": now,
            },
        )
    else:
        statement = statement.on_conflict_do_nothing(constraint="uq_embedding_set_profile")
    row = db.scalar(statement.returning(EmbeddingSet).execution_options(populate_existing=True))
    if row is not None:
        log_event("Embedding set queued", row)
    return row is not None


def prepare_deletion(db: Session, document: Document) -> None:
    rows = list(
        db.scalars(
            select(EmbeddingSet)
            .where(
                EmbeddingSet.workspace_id == document.workspace_id,
                EmbeddingSet.document_id == document.id,
                EmbeddingSet.status.in_(("pending", "retry_wait", "processing")),
            )
            .with_for_update()
        )
    )
    if any(row.status == "processing" for row in rows):
        raise ApplicationError(409, "embedding_running", "Wait for indexing before deleting.")
    for row in rows:
        row.status = "failed"
        row.failure_code = "document_deleting"
        row.completed_at = datetime.now(UTC)


@dataclass(frozen=True)
class Claim:
    id: UUID
    workspace_id: UUID
    chunk_set_id: UUID
    profile_id: UUID
    token: UUID
    expected: int


def lock(db: Session, set_id: UUID) -> EmbeddingSet | None:
    scope = db.execute(
        select(EmbeddingSet.workspace_id, EmbeddingSet.document_id).where(
            EmbeddingSet.id == set_id,
        )
    ).one_or_none()
    if scope is None:
        return None
    document = db.scalar(
        select(Document)
        .where(
            Document.id == scope.document_id,
            Document.workspace_id == scope.workspace_id,
            Document.storage_status == StorageStatus.UPLOADED,
        )
        .with_for_update()
    )
    if document is None:
        return None
    return db.scalar(
        select(EmbeddingSet)
        .where(
            EmbeddingSet.id == set_id,
            EmbeddingSet.workspace_id == document.workspace_id,
            EmbeddingSet.document_id == document.id,
        )
        .with_for_update()
    )


def claim_set(db: Session, settings: Settings, set_id: UUID) -> Claim | None:
    with db.begin():
        row = lock(db, set_id)
        now = datetime.now(UTC)
        if (
            row is None
            or row.status not in {"pending", "retry_wait"}
            or row.available_at > now
            or row.attempt_count >= row.max_attempts
        ):
            return None
        row.status = "processing"
        row.attempt_count += 1
        row.started_at = row.started_at or now
        row.claim_token = uuid4()
        row.lease_expires_at = now + timedelta(seconds=settings.embedding_lease_seconds)
        log_event("Embedding set claimed", row)
        return Claim(
            row.id,
            row.workspace_id,
            row.chunk_set_id,
            row.profile_id,
            row.claim_token,
            row.expected_chunk_count,
        )


def owns(row: EmbeddingSet, claim: Claim) -> bool:
    return (
        row.workspace_id == claim.workspace_id
        and row.chunk_set_id == claim.chunk_set_id
        and row.profile_id == claim.profile_id
        and row.status == "processing"
        and row.claim_token == claim.token
        and row.lease_expires_at > datetime.now(UTC)
    )


def failure(row: EmbeddingSet, settings: Settings, code: str, *, retryable: bool) -> None:
    now = datetime.now(UTC)
    row.claim_token = row.lease_expires_at = None
    row.failure_code = code
    if retryable and row.attempt_count < row.max_attempts:
        delay = min(600, settings.embedding_retry_base_seconds * 2 ** (row.attempt_count - 1))
        row.status = "retry_wait"
        row.available_at = row.dispatch_after = now + timedelta(
            seconds=delay + uniform(0, delay / 4)
        )
    else:
        row.status = "failed"
        row.completed_at = now
    log_event("Embedding attempt failed", row, status=row.status, failure_code=code)


def record_failure(
    db: Session, settings: Settings, claim: Claim, code: str, *, retryable: bool
) -> bool:
    with db.begin():
        row = lock(db, claim.id)
        if row is None or not owns(row, claim):
            return False
        failure(row, settings, code, retryable=retryable)
        return True


def recover(db: Session, settings: Settings, limit: int) -> int:
    now = datetime.now(UTC)
    with db.begin():
        expired = list(
            db.scalars(
                select(EmbeddingSet.id)
                .where(
                    EmbeddingSet.status == "processing",
                    EmbeddingSet.lease_expires_at <= now,
                )
                .order_by(EmbeddingSet.lease_expires_at, EmbeddingSet.id)
                .limit(limit)
            )
        )
    recovered = 0
    for identity in expired:
        with db.begin():
            row = lock(db, identity)
            if row and row.status == "processing" and row.lease_expires_at <= now:
                failure(row, settings, "worker_interrupted", retryable=True)
                recovered += 1
    return recovered


def publish(db: Session, claim: Claim, vectors: list[dict], metrics: dict) -> bool:
    from time import perf_counter

    start = perf_counter()
    with db.begin():
        row = lock(db, claim.id)
        if row is None or not owns(row, claim):
            return False
        if len(vectors) != row.expected_chunk_count:
            raise ValueError("The embedding set is incomplete.")
        db.execute(insert(ChunkEmbedding), vectors)
        if not owns(row, claim):
            db.rollback()
            return False
        row.status = "completed"
        row.claim_token = row.lease_expires_at = None
        row.completed_at = datetime.now(UTC)
        row.failure_code = None
        row.cache_hit_count = metrics["cache_hits"]
        row.computed_count = metrics["computed_count"]
        metrics["persistence_ms"] = round((perf_counter() - start) * 1000, 2)
        metrics["total_ms"] = round(metrics["total_ms"] + metrics["persistence_ms"], 2)
        metrics["chunks_per_second"] = round(
            len(vectors) * 1000 / max(metrics["total_ms"], 0.01), 2
        )
        row.metrics = metrics
    log_event("Embedding set committed", row, **metrics)
    return True
