import argparse
import logging
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

from celery import Celery
from kombu.exceptions import OperationalError
from redis.exceptions import RedisError
from sqlalchemy import case, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import configure_logging
from app.db.session import create_database_engine
from app.models.documents import Document, IngestionStatus, StorageStatus
from app.models.ingestion import ACTIVE_JOBS, IngestionJob, JobStatus, ParsedDocument
from app.services.ingestion.jobs import log_job, queue_document, recover_expired

logger = logging.getLogger(__name__)
TASK_NAME = "verity.ingest_document"


def dispatch(db: Session, celery: Celery, settings: Settings, limit: int) -> int:
    now = datetime.now(UTC)
    with db.begin():
        candidates = list(
            db.scalars(
                select(IngestionJob)
                .where(
                    IngestionJob.status.in_((JobStatus.PENDING, JobStatus.RETRY_WAIT)),
                    IngestionJob.available_at <= now,
                    IngestionJob.dispatch_after <= now,
                )
                .order_by(IngestionJob.available_at, IngestionJob.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        for job in candidates:
            job.dispatch_after = now + timedelta(
                seconds=max(30, settings.ingestion_task_hard_seconds)
            )
            job.celery_task_id = str(uuid4())
    published = 0
    for job in candidates:
        try:
            celery.send_task(TASK_NAME, args=[str(job.id)], task_id=job.celery_task_id, retry=False)
        except (OperationalError, RedisError, OSError):
            log_job("Ingestion delivery unavailable", job)
            break
        log_job("Ingestion task published", job)
        published += 1
    return published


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
    parser.add_argument("--limit", type=int, choices=range(1, 1001), default=25, metavar="1-1000")
    args = parser.parse_args()
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_database_engine(settings)
    try:
        with Session(engine, expire_on_commit=False) as db:
            if args.enqueue_existing:
                print(f"Queued {enqueue_previous(db, settings, args.limit)} existing documents")
            while True:
                try:
                    recovered = recover_expired(db, settings, args.limit)
                    sent = dispatch(db, celery_app, settings, args.limit)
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
