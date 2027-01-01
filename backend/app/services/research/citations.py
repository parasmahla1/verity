from collections import defaultdict
from math import isfinite
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.models.chunks import DocumentChunk
from app.models.documents import Document, StorageStatus
from app.models.ingestion import ParsedDocument, ParsedElement, ParsedPage
from app.models.research import Candidate, Citation, RetrievalRun
from app.schemas.ingestion import COORDINATES, Box, Region, valid_box

Precision = Literal["exact_passage", "approximate_region", "page_only", "unavailable"]
Span = tuple[int, int]


class CitationRegion(BaseModel):
    bounding_box: Box
    mapping_quality: Literal["exact", "approximate"]


class CitationPage(BaseModel):
    page_number: int
    precision: Precision
    width: float | None
    height: float | None
    rotation: int | None
    regions: list[CitationRegion]


class ResolvedCitation(BaseModel):
    message_id: UUID
    evidence_id: str
    document_id: UUID
    document_name: str
    parsed_document_id: UUID
    chunk_id: UUID
    availability: Literal["available", "unavailable"]
    precision: Precision
    quote: str | None
    excerpt: str | None
    chunk_text_start: int | None
    chunk_text_end: int | None
    section_path: list[str]
    coordinate_system: str = COORDINATES
    pages: list[CitationPage]


def quote_offsets(text: str, quote: str) -> Span | None:
    if not quote.strip() or len(quote) > 1200:
        return None
    start = text.find(quote)
    if start < 0 or start != text.rfind(quote):
        return None
    return start, start + len(quote)


def valid_span(start, end, size: int) -> bool:
    return type(start) is int and type(end) is int and 0 <= start < end <= size


def locate(
    chunk_text: str,
    segments: list[dict],
    elements: dict[int, ParsedElement],
    pages: dict[int, ParsedPage],
    page_numbers: list[int],
    page_count: int,
    quote: Span | None,
) -> tuple[Precision, list[CitationPage]]:
    left, right = quote or (0, len(chunk_text))
    regions: dict[int, dict[Box, CitationRegion]] = defaultdict(dict)
    relevant: set[int] = set()
    exact_offsets: set[int] = set()
    incomplete: set[int] = set()
    for segment in segments:
        if segment.get("role") != "primary":
            continue
        start, end = segment.get("chunk_text_start"), segment.get("chunk_text_end")
        if not valid_span(start, end, len(chunk_text)) or start >= right or end <= left:
            continue
        element = elements.get(segment.get("parsed_element_ordinal"))
        if element is None:
            continue
        segment_pages = {
            number
            for number in segment.get("page_numbers", [])
            if type(number) is int and number in element.page_numbers and 1 <= number <= page_count
        }
        source_start, source_end = (
            segment.get("element_text_start"),
            segment.get("element_text_end"),
        )
        if (
            not valid_span(source_start, source_end, len(element.source_text))
            or chunk_text[start:end] != element.source_text[source_start:source_end]
        ):
            relevant.update(segment_pages)
            incomplete.update(segment_pages)
            continue
        begin = source_start + max(left - start, 0)
        finish = source_start + min(right, end) - start
        covered: set[int] = set()
        matched: set[int] = set()
        for raw in element.source_regions:
            try:
                region = Region.model_validate(raw)
            except ValidationError:
                continue
            page = pages.get(region.page_number)
            if (
                page is None
                or region.page_number not in segment_pages
                or not valid_box(region.bounding_box, page.width, page.height)
                or not valid_span(region.text_start, region.text_end, len(element.source_text))
            ):
                continue
            overlap_start, overlap_end = max(begin, region.text_start), min(finish, region.text_end)
            if overlap_start >= overlap_end:
                continue
            full = begin <= region.text_start and region.text_end <= finish
            exact = quote is not None and full and region.mapping == "exact"
            box = region.bounding_box
            stored = regions[region.page_number].get(box)
            if stored is None or not exact:
                regions[region.page_number][box] = CitationRegion(
                    bounding_box=box, mapping_quality="exact" if exact else "approximate"
                )
            covered.update(range(overlap_start, overlap_end))
            matched.add(region.page_number)
            if exact:
                exact_offsets.update(
                    range(start + overlap_start - source_start, start + overlap_end - source_start)
                )
        missing = any(
            not element.source_text[offset].isspace() and offset not in covered
            for offset in range(begin, finish)
        )
        if missing:
            incomplete.update(segment_pages)
        relevant.update(segment_pages if missing or not matched else matched)
    if not relevant:
        relevant.update(
            number for number in page_numbers if type(number) is int and 1 <= number <= page_count
        )

    result = []
    for number in sorted(relevant):
        page = pages.get(number)
        boxes = list(regions[number].values())
        precision: Precision = "page_only"
        if boxes:
            precision = (
                "exact_passage"
                if number not in incomplete and all(box.mapping_quality == "exact" for box in boxes)
                else "approximate_region"
            )
        result.append(
            CitationPage(
                page_number=number,
                precision=precision,
                regions=boxes,
                width=page.width if page and isfinite(page.width) else None,
                height=page.height if page and isfinite(page.height) else None,
                rotation=page.rotation if page else None,
            )
        )

    if not result:
        return "unavailable", result
    if any(item.regions for item in result):
        if (
            quote is not None
            and all(item.precision == "exact_passage" for item in result)
            and all(chunk_text[pos].isspace() or pos in exact_offsets for pos in range(left, right))
        ):
            return "exact_passage", result
        return "approximate_region", result
    return "page_only", result


def resolve(
    db: Session,
    workspace_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    evidence_id: str,
    *,
    assessed_run: UUID | None = None,
) -> ResolvedCitation:
    statement = (
        select(Citation, DocumentChunk, Document, ParsedDocument)
        .select_from(Candidate)
        .join(RetrievalRun, RetrievalRun.id == Candidate.run_id)
        .outerjoin(
            Citation,
            and_(
                Citation.run_id == Candidate.run_id,
                Citation.evidence_id == Candidate.evidence_id,
                Citation.message_id == message_id,
            ),
        )
        .join(
            DocumentChunk,
            and_(
                DocumentChunk.id == Candidate.chunk_id,
                DocumentChunk.chunk_set_id == Candidate.chunk_set_id,
            ),
        )
        .join(
            Document,
            and_(Document.id == Candidate.document_id, Document.workspace_id == workspace_id),
        )
        .join(
            ParsedDocument,
            and_(
                ParsedDocument.id == Candidate.parsed_document_id,
                ParsedDocument.document_id == Document.id,
                ParsedDocument.workspace_id == workspace_id,
            ),
        )
        .where(
            RetrievalRun.workspace_id == workspace_id,
            RetrievalRun.conversation_id == conversation_id,
            RetrievalRun.status == "completed",
            Candidate.workspace_id == workspace_id,
            Candidate.evidence_id == evidence_id,
            Document.storage_status == StorageStatus.UPLOADED,
        )
    )
    if assessed_run is None:
        statement = statement.where(Citation.message_id == message_id)
    else:
        statement = statement.where(Candidate.run_id == assessed_run)
    row = db.execute(statement).one_or_none()
    if not row:
        raise ApplicationError(404, "citation_not_found", "The cited source is unavailable.")
    citation, chunk, document, parsed = row
    current = parsed.source_content_hash == document.content_hash
    quote = None
    if (
        current
        and citation is not None
        and valid_span(citation.quote_start, citation.quote_end, len(chunk.text))
    ):
        quote = (citation.quote_start, citation.quote_end)
    precision, locations = "unavailable", []
    if current:
        ordinals = {
            entry["parsed_element_ordinal"]
            for entry in chunk.source_segments
            if entry.get("role") == "primary" and type(entry.get("parsed_element_ordinal")) is int
        }
        elements = {
            element.reading_order: element
            for element in db.scalars(
                select(ParsedElement).where(
                    ParsedElement.parsed_document_id == parsed.id,
                    ParsedElement.reading_order.in_(ordinals),
                )
            )
        }
        pages = {
            page.page_number: page
            for page in db.scalars(
                select(ParsedPage).where(ParsedPage.parsed_document_id == parsed.id)
            )
        }
        precision, locations = locate(
            chunk.text,
            chunk.source_segments,
            elements,
            pages,
            chunk.page_numbers,
            parsed.page_count,
            quote,
        )
    return ResolvedCitation(
        message_id=message_id,
        evidence_id=evidence_id,
        document_id=document.id,
        document_name=document.name,
        parsed_document_id=parsed.id,
        chunk_id=chunk.id,
        availability="available" if current and locations else "unavailable",
        precision=precision,
        quote=chunk.text[slice(*quote)] if quote else None,
        excerpt=chunk.text if current and not quote else None,
        chunk_text_start=quote[0] if quote else None,
        chunk_text_end=quote[1] if quote else None,
        section_path=chunk.section_path if current else [],
        pages=locations,
    )
