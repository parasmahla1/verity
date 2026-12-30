import logging
from time import perf_counter
from uuid import UUID

from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.chunking.analysis import statistics
from app.chunking.engine import generate
from app.chunking.tokenizer import TokenizerUnavailable
from app.chunking.types import ChunkingLimit, Element, ParsedInput, Region
from app.core.config import Settings
from app.models.ingestion import ParsedDocument, ParsedElement
from app.services.chunking.jobs import Claim, claim_set, fail, publish, rows_for

logger = logging.getLogger(__name__)


def load_source(
    db: Session, workspace_id: UUID, document_id: UUID, parsed_id: UUID, settings: Settings
) -> ParsedInput | None:
    parsed = db.scalar(
        select(ParsedDocument).where(
            ParsedDocument.id == parsed_id,
            ParsedDocument.workspace_id == workspace_id,
            ParsedDocument.document_id == document_id,
        )
    )
    if parsed is None:
        return None
    if parsed.character_count > settings.chunk_max_input_characters:
        raise ChunkingLimit("The parsed document exceeds the configured chunk input limit.")
    elements = db.scalars(
        select(ParsedElement)
        .join(ParsedDocument, ParsedDocument.id == ParsedElement.parsed_document_id)
        .where(
            ParsedElement.parsed_document_id == parsed_id,
            ParsedDocument.workspace_id == workspace_id,
            ParsedDocument.document_id == document_id,
        )
        .order_by(ParsedElement.reading_order)
    )
    return ParsedInput(
        parsed_id,
        tuple(
            Element(
                row.reading_order,
                row.source_text,
                row.element_type,
                tuple(row.section_path),
                tuple(row.page_numbers),
                tuple(Region(**region) for region in row.source_regions),
                row.metadata_json,
            )
            for row in elements
        ),
    )


def generate_attempt(db: Session, settings: Settings, claim: Claim) -> str:
    with db.begin():
        document = load_source(db, claim.workspace_id, claim.document_id, claim.parsed_id, settings)
    if document is None:
        return "superseded"
    start = perf_counter()
    chunks = generate(document, claim.configuration, settings.chunk_max_count)
    summary = statistics(document, chunks, claim.configuration.minimum_preferred_chunk_tokens)
    if not chunks or summary["uncovered_characters"]:
        raise ValueError("Incomplete source coverage")
    summary["execution_ms"] = round((perf_counter() - start) * 1000, 2)
    rows = rows_for(claim, chunks)
    return "completed" if publish(db, settings, claim, rows, summary) else "superseded"


def run(db: Session, settings: Settings, set_id: UUID) -> str:
    try:
        claim = claim_set(db, settings, set_id)
    except (SQLAlchemyError, SoftTimeLimitExceeded):
        logger.warning("Could not claim chunk set", extra={"fields": {"chunk_set_id": str(set_id)}})
        return "unconfirmed"
    if claim is None:
        return "skipped"
    try:
        return generate_attempt(db, settings, claim)
    except TokenizerUnavailable:
        code, retryable = "tokenizer_unavailable", False
    except ChunkingLimit:
        code, retryable = "resource_limit", False
    except ValueError:
        code, retryable = "invalid_output", False
    except SQLAlchemyError:
        code, retryable = "database_unavailable", True
    except SoftTimeLimitExceeded:
        code, retryable = "worker_interrupted", True
    try:
        return code if fail(db, settings, claim, code, retryable=retryable) else "superseded"
    except (SQLAlchemyError, SoftTimeLimitExceeded):
        logger.warning(
            "Could not record chunk outcome", extra={"fields": {"chunk_set_id": str(set_id)}}
        )
        return "unconfirmed"
