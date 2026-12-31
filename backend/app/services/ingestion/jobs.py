import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from random import uniform
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, insert, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.models.documents import Document, IngestionStatus, StorageStatus
from app.models.ingestion import (
    ACTIVE_JOBS,
    IngestionJob,
    JobStatus,
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)
from app.schemas.ingestion import (
    FORMAT_VERSION,
    IngestionView,
    JobView,
    ParsedResult,
    ParsedSummary,
    ParserConfig,
)
from app.services.chunking.jobs import enqueue_defaults, enqueue_native
from app.services.ingestion.models import MODEL_REVISIONS
from app.services.ingestion.parser import IngestionError, validate_budget
from app.services.research.history import invalidate_source

logger = logging.getLogger(__name__)
PARSER_VERSIONS = {"pymupdf": "2.3", "docling": "2.159.2"}


def log_job(message: str, job: IngestionJob, **extra) -> None:
    logger.info(
        message,
        extra={
            "fields": {
                "workspace_id": str(job.workspace_id),
                "document_id": str(job.document_id),
                "ingestion_job_id": str(job.id),
                "attempt": job.attempt_count,
                "parser_name": job.parser_name,
                **extra,
            }
        },
    )


def document_lock(db: Session, workspace_id: UUID, document_id: UUID) -> Document | None:
    return db.scalar(
        select(Document)
        .where(Document.workspace_id == workspace_id, Document.id == document_id)
        .with_for_update()
    )


def active_job(db: Session, document: Document) -> IngestionJob | None:
    return db.scalar(
        select(IngestionJob)
        .where(
            IngestionJob.workspace_id == document.workspace_id,
            IngestionJob.document_id == document.id,
            IngestionJob.status.in_(ACTIVE_JOBS),
        )
        .with_for_update()
    )


def queue_document(
    db: Session, document: Document, settings: Settings, requested_by: UUID | None
) -> IngestionJob:
    if document.storage_status != StorageStatus.UPLOADED:
        raise ApplicationError(
            409, "document_unavailable", "Only uploaded documents can be processed."
        )
    if active_job(db, document):
        raise ApplicationError(
            409, "ingestion_active", "An ingestion job is already queued or processing."
        )
    now = datetime.now(UTC)
    config = ParserConfig(
        provider=settings.document_parser_provider,
        model_revisions=MODEL_REVISIONS if settings.document_parser_provider == "docling" else {},
        max_pages=settings.document_max_pages,
        max_characters=settings.document_max_extracted_characters,
        max_elements=settings.document_max_elements,
        timeout_seconds=settings.document_parse_timeout_seconds,
        memory_mib=settings.document_parse_memory_mib,
        max_file_bytes=settings.max_document_size_bytes,
    )
    job = IngestionJob(
        workspace_id=document.workspace_id,
        document_id=document.id,
        requested_by=requested_by,
        status=JobStatus.PENDING,
        attempt_count=0,
        max_attempts=settings.ingestion_max_attempts,
        parser_name=config.provider,
        parser_version=PARSER_VERSIONS[config.provider],
        configuration=config.model_dump(mode="json"),
        available_at=now,
        dispatch_after=now,
    )
    document.ingestion_failure_code = None
    document.ingestion_status = IngestionStatus.PENDING
    db.add(job)
    db.flush()
    log_job("Ingestion job queued", job)
    return job


def prepare_deletion(db: Session, document: Document) -> None:
    job = active_job(db, document)
    if job and job.status == JobStatus.RUNNING:
        raise ApplicationError(
            409, "ingestion_running", "Wait for document processing to finish before deleting."
        )
    if job:
        job.status = JobStatus.FAILED
        job.failure_code = "document_deleting"
        job.failure_message = "Processing stopped for document deletion."
        job.completed_at = datetime.now(UTC)
        document.ingestion_status = IngestionStatus.FAILED
        document.ingestion_failure_code = job.failure_code


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    workspace_id: UUID
    document_id: UUID
    token: UUID
    storage_key: str
    size: int
    digest: str
    parser_version: str
    config: ParserConfig
    attempt: int


def lock_job(db: Session, job_id: UUID) -> tuple[Document, IngestionJob] | None:
    scope = db.execute(
        select(IngestionJob.workspace_id, IngestionJob.document_id).where(IngestionJob.id == job_id)
    ).one_or_none()
    if not scope:
        return None
    document = document_lock(db, scope.workspace_id, scope.document_id)
    if not document:
        return None
    job = db.scalar(
        select(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.workspace_id == document.workspace_id,
            IngestionJob.document_id == document.id,
        )
        .with_for_update()
    )
    return (document, job) if job else None


def claim_job(db: Session, settings: Settings, job_id: UUID, task_id: str) -> Claim | None:
    with db.begin():
        locked = lock_job(db, job_id)
        if not locked:
            return None
        document, job = locked
        now = datetime.now(UTC)
        if (
            document.storage_status != StorageStatus.UPLOADED
            or job.status not in {JobStatus.PENDING, JobStatus.RETRY_WAIT}
            or job.available_at > now
            or job.attempt_count >= job.max_attempts
        ):
            return None
        config = ParserConfig.model_validate(job.configuration)
        token = uuid4()
        job.status = JobStatus.RUNNING
        job.claim_token = token
        job.attempt_count += 1
        job.celery_task_id = task_id
        job.claimed_at = now
        job.started_at = job.started_at or now
        job.lease_expires_at = now + timedelta(seconds=settings.ingestion_lease_seconds)
        document.ingestion_status = IngestionStatus.PROCESSING
        log_job("Ingestion job claimed", job)
        return Claim(
            job.id,
            document.workspace_id,
            document.id,
            token,
            document.storage_key,
            document.size_bytes,
            document.content_hash,
            job.parser_version,
            config,
            job.attempt_count,
        )


def owns_attempt(document: Document, job: IngestionJob, claim: Claim) -> bool:
    return (
        document.workspace_id == claim.workspace_id
        and document.id == claim.document_id
        and document.storage_status == StorageStatus.UPLOADED
        and document.content_hash == claim.digest
        and job.status == JobStatus.RUNNING
        and job.claim_token == claim.token
        and job.lease_expires_at is not None
        and job.lease_expires_at > datetime.now(UTC)
    )


def clear_claim(job: IngestionJob) -> None:
    job.claim_token = None
    job.lease_expires_at = None


def retry_or_fail(
    document: Document, job: IngestionJob, settings: Settings, error: IngestionError
) -> None:
    now = datetime.now(UTC)
    clear_claim(job)
    document.ingestion_failure_code = error.code
    job.failure_code = error.code
    job.failure_message = str(error)
    if error.retryable and job.attempt_count < job.max_attempts:
        delay = min(600, settings.ingestion_retry_base_seconds * 2 ** (job.attempt_count - 1))
        ready = now + timedelta(seconds=delay + uniform(0, delay * 0.25))
        job.status = JobStatus.RETRY_WAIT
        job.available_at = job.dispatch_after = ready
        document.ingestion_status = IngestionStatus.RETRY_WAIT
        log_job("Ingestion retry scheduled", job, failure_code=error.code)
    else:
        job.status = JobStatus.FAILED
        job.completed_at = now
        document.ingestion_status = IngestionStatus.FAILED
        log_job("Ingestion job failed", job, failure_code=error.code)


def record_failure(db: Session, settings: Settings, claim: Claim, error: IngestionError) -> bool:
    with db.begin():
        locked = lock_job(db, claim.job_id)
        if not locked or not owns_attempt(*locked, claim):
            return False
        retry_or_fail(*locked, settings, error)
        return True


def publish_result(db: Session, settings: Settings, claim: Claim, result: ParsedResult) -> bool:
    validate_budget(result, claim.config)
    with db.begin():
        locked = lock_job(db, claim.job_id)
        if not locked or not owns_attempt(*locked, claim):
            return False
        document, job = locked
        invalidate_source(db, claim.workspace_id, claim.document_id)
        db.execute(
            delete(ParsedDocument).where(
                ParsedDocument.workspace_id == claim.workspace_id,
                ParsedDocument.document_id == claim.document_id,
            )
        )
        representation = ParsedDocument(
            workspace_id=claim.workspace_id,
            document_id=claim.document_id,
            ingestion_job_id=job.id,
            parser_name=job.parser_name,
            parser_version=job.parser_version,
            parser_config=job.configuration,
            source_content_hash=claim.digest,
            page_count=len(result.pages),
            element_count=len(result.elements),
            character_count=sum(len(element.source_text) for element in result.elements),
            representation_version=FORMAT_VERSION,
        )
        db.add(representation)
        db.flush()
        db.execute(
            insert(ParsedPage),
            [
                {
                    "parsed_document_id": representation.id,
                    "page_number": page.page_number,
                    "width": page.width,
                    "height": page.height,
                    "rotation": page.rotation,
                    "geometry": page.model_dump(
                        mode="json", include={"media_box", "crop_box", "rotation_matrix"}
                    ),
                }
                for page in result.pages
            ],
        )
        db.execute(
            insert(ParsedElement),
            [
                {
                    "parsed_document_id": representation.id,
                    "reading_order": order,
                    "element_type": element.element_type,
                    "source_text": element.source_text,
                    "page_numbers": element.page_numbers,
                    "section_path": element.section_path,
                    "source_regions": [
                        part.model_dump(mode="json") for part in element.source_regions
                    ],
                    "metadata_json": element.metadata,
                }
                for order, element in enumerate(result.elements, 1)
            ],
        )
        enqueue_defaults(db, representation, settings)
        enqueue_native(db, representation, settings)
        # Database writes may take time. Roll back the replacement if the lease expired during them.
        if not owns_attempt(document, job, claim):
            db.rollback()
            return False
        clear_claim(job)
        job.status = JobStatus.SUCCEEDED
        job.failure_code = job.failure_message = None
        job.completed_at = datetime.now(UTC)
        document.ingestion_failure_code = None
        document.ingestion_status = IngestionStatus.PARSED
    log_job("Ingestion representation committed", job)
    return True


def recover_expired(db: Session, settings: Settings, limit: int) -> int:
    now = datetime.now(UTC)
    with db.begin():
        ids = list(
            db.scalars(
                select(IngestionJob.id)
                .where(
                    IngestionJob.status == JobStatus.RUNNING,
                    IngestionJob.lease_expires_at <= now,
                )
                .order_by(IngestionJob.lease_expires_at, IngestionJob.id)
                .limit(limit)
            )
        )
    recovered = 0
    for job_id in ids:
        with db.begin():
            locked = lock_job(db, job_id)
            if not locked:
                continue
            document, job = locked
            if (
                job.status == JobStatus.RUNNING
                and job.lease_expires_at
                and job.lease_expires_at <= now
            ):
                retry_or_fail(
                    document, job, settings, IngestionError("worker_interrupted", retryable=True)
                )
                recovered += 1
    return recovered


def ingestion_view(db: Session, workspace_id: UUID, document_id: UUID) -> IngestionView:
    latest_job = (
        select(IngestionJob.id)
        .where(
            IngestionJob.workspace_id == Document.workspace_id,
            IngestionJob.document_id == Document.id,
        )
        .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
        .limit(1)
        .correlate(Document)
        .scalar_subquery()
    )
    row = db.execute(
        select(Document.ingestion_status, IngestionJob, ParsedDocument)
        .select_from(Document)
        .outerjoin(IngestionJob, IngestionJob.id == latest_job)
        .outerjoin(
            ParsedDocument,
            and_(
                ParsedDocument.workspace_id == Document.workspace_id,
                ParsedDocument.document_id == Document.id,
            ),
        )
        .where(Document.workspace_id == workspace_id, Document.id == document_id)
    ).one_or_none()
    if row is None:
        raise ApplicationError(404, "document_not_found", "Document not found in this workspace.")
    status, job, parsed = row
    return IngestionView(
        ingestion_status=status,
        latest_job=JobView.model_validate(job) if job else None,
        parsed=ParsedSummary.model_validate(parsed) if parsed else None,
    )
