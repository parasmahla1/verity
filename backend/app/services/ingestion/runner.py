import logging
import os
import signal
import subprocess
import sys
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import UUID

from billiard.exceptions import SoftTimeLimitExceeded
from botocore.exceptions import BotoCoreError
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.schemas.ingestion import ParsedResult
from app.services.ingestion.child import ERROR_CODES
from app.services.ingestion.jobs import Claim, claim_job, publish_result, record_failure
from app.services.ingestion.parser import MAX_OUTPUT_BYTES, IngestionError, validate_budget
from app.services.storage import PDF_TYPE, ObjectMetadata, S3Storage, StorageError

logger = logging.getLogger(__name__)
BACKEND = Path(__file__).resolve().parents[3]


def download_original(storage: S3Storage, claim: Claim, target: Path) -> None:
    if claim.size > claim.config.max_file_bytes:
        raise IngestionError("resource_limit")
    expected = ObjectMetadata(claim.size, PDF_TYPE, claim.digest)
    try:
        details = storage.stat(claim.storage_key)
        if details is None:
            raise IngestionError("source_missing")
        if details != expected:
            raise IngestionError("source_mismatch")
        metadata, stream = storage.download(claim.storage_key)
        try:
            if metadata != expected:
                raise IngestionError("source_mismatch")
            size = 0
            digest = sha256()
            with target.open("wb") as file:
                for block in stream.iter_chunks(64 * 1024):
                    size += len(block)
                    if size > claim.size:
                        raise IngestionError("source_mismatch")
                    digest.update(block)
                    file.write(block)
            if size != claim.size or digest.hexdigest() != claim.digest:
                raise IngestionError("source_mismatch")
        finally:
            stream.close()
    except (StorageError, BotoCoreError, OSError):
        raise IngestionError("storage_unavailable", retryable=True) from None


def parse_isolated(source: Path, output: Path, claim: Claim, settings: Settings) -> ParsedResult:
    command = [
        sys.executable,
        "-m",
        "app.services.ingestion.child",
        str(source),
        str(output),
        claim.config.model_dump_json(),
        str(os.getpid()),
        claim.parser_version,
        str(settings.docling_artifacts_path or ""),
    ]
    environment = {
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "OMP_NUM_THREADS": "2",
        "OPENBLAS_NUM_THREADS": "2",
        "MKL_NUM_THREADS": "2",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    with subprocess.Popen(
        command,
        cwd=BACKEND,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as process:
        try:
            code = process.wait(timeout=claim.config.timeout_seconds)
        except subprocess.TimeoutExpired:
            raise IngestionError("parse_timeout") from None
        finally:
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()

    if code:
        if code in {-signal.SIGXCPU, -signal.SIGXFSZ, -signal.SIGKILL}:
            raise IngestionError("resource_limit")
        error = next((key for key, value in ERROR_CODES.items() if value == code), "parse_failed")
        raise IngestionError(error)
    try:
        with output.open("rb") as file:
            data = file.read(MAX_OUTPUT_BYTES + 1)
        if len(data) > MAX_OUTPUT_BYTES:
            raise IngestionError("resource_limit")
        result = ParsedResult.model_validate_json(data)
        validate_budget(result, claim.config)
        return result
    except (OSError, ValidationError):
        raise IngestionError("invalid_representation") from None


def run_job(db: Session, storage: S3Storage, settings: Settings, job_id: UUID, task_id: str) -> str:
    try:
        claim = claim_job(db, settings, job_id, task_id)
    except SQLAlchemyError:
        logger.warning(
            "Could not claim ingestion job", extra={"fields": {"ingestion_job_id": str(job_id)}}
        )
        return "unconfirmed"
    if not claim:
        return "skipped"
    start = perf_counter()
    details = {
        "workspace_id": str(claim.workspace_id),
        "document_id": str(claim.document_id),
        "ingestion_job_id": str(claim.job_id),
        "parser_name": claim.config.provider,
        "attempt": claim.attempt,
    }
    try:
        with TemporaryDirectory(prefix="verity-parse-") as directory:
            source = Path(directory) / "original.pdf"
            download_original(storage, claim, source)
            downloaded = perf_counter()
            result = parse_isolated(source, Path(directory) / "result.json", claim, settings)
        parsed = perf_counter()
        logger.info(
            "Ingestion parser completed",
            extra={
                "fields": {
                    **details,
                    "download_ms": round((downloaded - start) * 1000),
                    "parse_ms": round((parsed - downloaded) * 1000),
                }
            },
        )
        if not publish_result(db, settings, claim, result):
            return "superseded"
        committed = perf_counter()
        logger.info(
            "Ingestion attempt completed",
            extra={
                "fields": {
                    **details,
                    "persist_ms": round((committed - parsed) * 1000),
                    "total_ms": round((committed - start) * 1000),
                }
            },
        )
        return "parsed"
    except SoftTimeLimitExceeded:
        error = IngestionError("worker_interrupted", retryable=True)
    except IngestionError as failure:
        error = failure
    except SQLAlchemyError:
        error = IngestionError("database_unavailable", retryable=True)
    except OSError:
        error = IngestionError("worker_interrupted", retryable=True)
    try:
        return error.code if record_failure(db, settings, claim, error) else "superseded"
    except (SQLAlchemyError, SoftTimeLimitExceeded):
        logger.warning("Ingestion outcome could not be recorded", extra={"fields": details})
        return "unconfirmed"
