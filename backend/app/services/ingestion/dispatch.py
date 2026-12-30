import argparse
import logging
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

from celery import Celery
from kombu.exceptions import OperationalError
from redis.exceptions import RedisError
from sqlalchemy import case, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.chunking.types import STRATEGIES
from app.core.config import Settings
from app.core.logging import configure_logging
from app.db.session import create_database_engine
from app.models.chunks import ChunkSet
from app.models.documents import Document, IngestionStatus, StorageStatus
from app.models.embeddings import EmbeddingSet
from app.models.ingestion import ACTIVE_JOBS, IngestionJob, JobStatus, ParsedDocument
from app.services.chunking.jobs import defaults, enqueue_defaults, log_event
from app.services.chunking.jobs import recover as recover_chunks
from app.services.embeddings.admin import backfill, inconsistencies
from app.services.embeddings.jobs import TASK_NAME as EMBEDDING_TASK
from app.services.embeddings.jobs import log_event as log_embedding
from app.services.embeddings.jobs import recover as recover_embeddings
from app.services.ingestion.jobs import log_job, queue_document, recover_expired

logger = logging.getLogger(__name__)
TASK_NAME = "verity.ingest_document"


def publish_tasks(
    db: Session,
    celery: Celery,
    model: type[IngestionJob] | type[ChunkSet] | type[EmbeddingSet],
    task: str,
    reservation_seconds: int,
    limit: int,
) -> int:
    now = datetime.now(UTC)
    deliveries = []
    with db.begin():
        candidates = db.scalars(
            select(model)
            .where(
                model.status.in_(("pending", "retry_wait")),
                model.available_at <= now,
                model.dispatch_after <= now,
            )
            .order_by(model.available_at, model.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        for row in candidates:
            row.dispatch_after = now + timedelta(seconds=max(30, reservation_seconds))
            task_id = str(uuid4())
            if isinstance(row, IngestionJob):
                row.celery_task_id = task_id
            deliveries.append((row, task_id))
    published = 0
    for row, task_id in deliveries:
        log = {IngestionJob: log_job, ChunkSet: log_event, EmbeddingSet: log_embedding}[type(row)]
        try:
            celery.send_task(task, args=[str(row.id)], task_id=task_id, retry=False)
        except (OperationalError, RedisError, OSError):
            log("Task delivery unavailable", row, task=task)
            break
        log("Task published", row, task=task)
        published += 1
    return published


def dispatch(db: Session, celery: Celery, settings: Settings, limit: int) -> int:
    return publish_tasks(
        db, celery, IngestionJob, TASK_NAME, settings.ingestion_task_hard_seconds, limit
    )


def dispatch_chunks(db: Session, celery: Celery, settings: Settings, limit: int) -> int:
    return publish_tasks(
        db,
        celery,
        ChunkSet,
        "verity.chunk_document",
        settings.chunk_process_timeout_seconds + 10,
        limit,
    )


def dispatch_embeddings(db: Session, celery: Celery, settings: Settings, limit: int) -> int:
    if not settings.embedding_enabled:
        return 0
    return publish_tasks(
        db, celery, EmbeddingSet, EMBEDDING_TASK, settings.embedding_timeout_seconds + 10, limit
    )


def enqueue_existing_chunks(db: Session, settings: Settings, limit: int) -> int:
    fingerprints = [defaults(settings, strategy).fingerprint for strategy in STRATEGIES]
    missing = [
        ~select(ChunkSet.id)
        .where(
            ChunkSet.parsed_document_id == ParsedDocument.id,
            ChunkSet.configuration_hash == value,
        )
        .exists()
        for value in fingerprints
    ]
    with db.begin():
        parsed_rows = list(
            db.scalars(
                select(ParsedDocument)
                .join(
                    Document,
                    (Document.id == ParsedDocument.document_id)
                    & (Document.workspace_id == ParsedDocument.workspace_id),
                )
                .where(Document.storage_status == StorageStatus.UPLOADED, or_(*missing))
                .order_by(Document.id)
                .limit(limit)
                .with_for_update(of=Document, skip_locked=True)
            )
        )
        return sum(enqueue_defaults(db, parsed, settings) for parsed in parsed_rows)


def enqueue_previous(db: Session, settings: Settings, limit: int) -> int:
    with db.begin():
        documents = list(
            db.scalars(
                select(Document)
                .where(
                    Document.storage_status == StorageStatus.UPLOADED,
                    Document.ingestion_status == IngestionStatus.NOT_STARTED,
                )
                .order_by(Document.created_at, Document.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        for document in documents:
            queue_document(db, document, settings, None)
        return len(documents)


def inconsistent(db: Session, limit: int) -> list[UUID]:
    active_status = (
        select(IngestionJob.status)
        .where(
            IngestionJob.document_id == Document.id,
            IngestionJob.workspace_id == Document.workspace_id,
            IngestionJob.status.in_(ACTIVE_JOBS),
        )
        .scalar_subquery()
    )
    expected = case(
        (Document.ingestion_status == IngestionStatus.PENDING, JobStatus.PENDING),
        (Document.ingestion_status == IngestionStatus.PROCESSING, JobStatus.RUNNING),
        (Document.ingestion_status == IngestionStatus.RETRY_WAIT, JobStatus.RETRY_WAIT),
    )
    has_result = (
        select(ParsedDocument.id)
        .where(
            ParsedDocument.document_id == Document.id,
            ParsedDocument.workspace_id == Document.workspace_id,
            ParsedDocument.source_content_hash == Document.content_hash,
        )
        .exists()
    )
    with db.begin():
        return list(
            db.scalars(
                select(Document.id)
                .where(
                    active_status.is_distinct_from(expected)
                    | (
                        active_status.is_not(None)
                        & (Document.storage_status != StorageStatus.UPLOADED)
                    )
                    | ((Document.ingestion_status == IngestionStatus.PARSED) & ~has_result)
                )
                .order_by(Document.id)
                .limit(limit)
            )
        )


def main():
    from app.workers.celery_app import celery_app

    parser = argparse.ArgumentParser(
        description="Dispatch and recover durable Verity ingestion jobs."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true")
    mode.add_argument("--enqueue-existing", action="store_true")
    mode.add_argument("--enqueue-chunks", action="store_true")
    mode.add_argument("--enqueue-embeddings", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--limit", type=int, choices=range(1, 1001), default=25, metavar="1-1000")
    args = parser.parse_args()
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_database_engine(settings)
    try:
        with Session(engine, expire_on_commit=False) as db:
            if args.enqueue_existing:
                print(f"Queued {enqueue_previous(db, settings, args.limit)} existing documents")
            if args.enqueue_chunks:
                print(f"Queued {enqueue_existing_chunks(db, settings, args.limit)} chunk sets")
            if args.enqueue_embeddings:
                chunks, embeddings = backfill(db, settings, args.limit, retry=args.retry_failed)
                print(f"Queued {chunks} native chunk sets and {embeddings} embedding sets")
            while True:
                try:
                    recovered = recover_expired(db, settings, args.limit)
                    sent = dispatch(db, celery_app, settings, args.limit)
                    chunk_recovered = recover_chunks(db, settings, args.limit)
                    chunk_sent = dispatch_chunks(db, celery_app, settings, args.limit)
                    embedding_recovered = recover_embeddings(db, settings, args.limit)
                    embedding_sent = dispatch_embeddings(db, celery_app, settings, args.limit)
                    if recovered:
                        logger.info(
                            "Recovered expired ingestion attempts",
                            extra={"fields": {"count": recovered}},
                        )
                    if not args.watch:
                        print(
                            f"Recovered {recovered} expired attempts and "
                            f"published {sent} deliveries"
                        )
                        print(
                            f"Recovered {chunk_recovered} chunk attempts and "
                            f"published {chunk_sent} chunk deliveries"
                        )
                        print(
                            f"Recovered {embedding_recovered} embedding attempts and "
                            f"published {embedding_sent} embedding deliveries"
                        )
                        for set_id in inconsistencies(db, args.limit):
                            print(f"Inconsistent completed embedding set {set_id}")
                        for document_id in inconsistent(db, args.limit):
                            print(f"Inconsistent ingestion state for document {document_id}")
                        return 0
                except SQLAlchemyError:
                    logger.warning("Ingestion dispatcher could not access the database")
                    if not args.watch:
                        return 1
                Event().wait(settings.ingestion_dispatch_interval_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
