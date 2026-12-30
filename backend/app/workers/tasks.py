from typing import Literal

from celery import shared_task


@shared_task(name="verity.diagnostic", ignore_result=False)
def diagnostic() -> dict[str, Literal["ok"]]:
    return {"status": "ok"}


@shared_task(bind=True, name="verity.ingest_document", acks_late=True, reject_on_worker_lost=True)
def ingest_document(self, job_id: str) -> str:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from app.core.config import Settings
    from app.core.logging import configure_logging
    from app.db.session import create_database_engine
    from app.services.ingestion.runner import run_job
    from app.services.storage import S3Storage

    try:
        job = UUID(job_id)
    except (TypeError, ValueError, AttributeError):
        return "invalid_job"
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_database_engine(settings)
    storage = S3Storage(settings)
    try:
        with Session(engine, expire_on_commit=False) as db:
            return run_job(db, storage, settings, job, self.request.id)
    finally:
        storage.close()
        engine.dispose()


@shared_task(name="verity.chunk_document", acks_late=True, reject_on_worker_lost=True)
def chunk_document(set_id: str) -> str:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from app.core.config import Settings
    from app.core.logging import configure_logging
    from app.db.session import create_database_engine
    from app.services.chunking.runner import run

    try:
        identity = UUID(set_id)
    except (TypeError, ValueError, AttributeError):
        return "invalid_chunk_set"
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_database_engine(settings)
    try:
        with Session(engine, expire_on_commit=False) as db:
            return run(db, settings, identity)
    finally:
        engine.dispose()


@shared_task(name="verity.embed_chunks", acks_late=True, reject_on_worker_lost=True)
def embed_chunks(set_id: str) -> str:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from app.core.config import Settings
    from app.core.logging import configure_logging
    from app.db.session import create_database_engine
    from app.services.embeddings.runner import run

    try:
        identity = UUID(set_id)
    except (TypeError, ValueError, AttributeError):
        return "invalid_embedding_set"
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_database_engine(settings)
    try:
        with Session(engine, expire_on_commit=False) as db:
            return run(db, settings, identity)
    finally:
        engine.dispose()
