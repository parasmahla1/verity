from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from app.schemas.ingestion import (
    Element,
    PageGeometry,
    ParsedResult,
    ParserConfig,
    Region,
    valid_box,
)

if TYPE_CHECKING:
    import pymupdf

MAX_OUTPUT_BYTES = 32 * 1024 * 1024

MESSAGES = {
    "invalid_pdf": "The PDF is damaged or cannot be read.",
    "encrypted_pdf": "Password-protected PDFs are unsupported.",
    "ocr_required": "No extractable text was found. This PDF requires OCR.",
    "resource_limit": "The PDF exceeds a configured parsing resource limit.",
    "parse_timeout": "Parsing exceeded its time limit.",
    "parser_unavailable": "The configured parser or its local assets are unavailable.",
    "parse_failed": "The PDF could not be parsed completely.",
    "invalid_representation": "The extracted representation could not be validated.",
    "source_missing": "The uploaded original could not be found.",
    "source_mismatch": "The uploaded original does not match its recorded size or checksum.",
    "storage_unavailable": "Private storage could not be read temporarily.",
    "database_unavailable": "The parsing result could not be saved temporarily.",
    "worker_interrupted": "The worker stopped before completing this attempt.",
}


class IngestionError(Exception):
    def __init__(self, code: str, *, retryable: bool = False) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(MESSAGES[code])


class DocumentParser(Protocol):
    def parse(self, source: Path, config: ParserConfig) -> ParsedResult: ...


def validate_budget(result: ParsedResult, config: ParserConfig) -> None:
    if (
        len(result.pages) > config.max_pages
        or len(result.elements) > config.max_elements
        or sum(len(element.source_text) for element in result.elements) > config.max_characters
    ):
        raise IngestionError("resource_limit")


def page_metadata(page: pymupdf.Page) -> PageGeometry:
    return PageGeometry(
        page_number=page.number + 1,
        width=page.cropbox.width,
        height=page.cropbox.height,
        rotation=page.rotation,
        media_box=tuple(page.mediabox),
        crop_box=tuple(page.cropbox),
        rotation_matrix=tuple(page.rotation_matrix),
    )


def text_block(block: dict, page: PageGeometry) -> Element | None:
    lines: list[str] = []
    regions: list[Region] = []
    fonts: dict[str, float] = {}
    offset = 0
    missing = 0
    for line in block.get("lines", []):
        parts = []
        for span in line["spans"]:
            value = span["text"].replace("\x00", "\ufffd")
            if not value:
                continue
            bounds = tuple(span["bbox"])
            if valid_box(bounds, page.width, page.height):
                regions.append(
                    Region(
                        page_number=page.page_number,
                        bounding_box=bounds,
                        text_start=offset,
                        text_end=offset + len(value),
                        mapping="exact",
                    )
                )
            else:
                missing += 1
            offset += len(value)
            parts.append(value)
            if len(fonts) < 16:
                fonts[span["font"][:100]] = span["size"]
        if parts:
            lines.append("".join(parts))
            offset += 1
    source_text = "\n".join(lines)
    if not source_text.strip():
        return None
    return Element(
        element_type="unknown",
        source_text=source_text,
        page_numbers=[page.page_number],
        source_regions=regions,
        metadata={
            "order": "pdf_content_order",
            "unmapped_spans": missing,
            "fonts": {name: size for name, size in fonts.items() if 0 < size < 10000},
        },
    )


class PyMuPDFParser:
    def parse(self, source: Path, config: ParserConfig) -> ParsedResult:
        import pymupdf

        try:
            document = pymupdf.open(source, filetype="pdf")
        except (ValueError, RuntimeError):
            raise IngestionError("invalid_pdf") from None
        with document:
            if document.needs_pass or document.is_encrypted:
                raise IngestionError("encrypted_pdf")
            if document.is_repaired or not document.page_count:
                raise IngestionError("invalid_pdf")
            if (
                document.page_count > config.max_pages
                or source.stat().st_size > config.max_file_bytes
            ):
                raise IngestionError("resource_limit")

            pages = []
            elements = []
            characters = 0
            for page in document:
                geometry = page_metadata(page)
                pages.append(geometry)
                flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
                for block in page.get_text("dict", flags=flags)["blocks"]:
                    if element := text_block(block, geometry):
                        characters += len(element.source_text)
                        elements.append(element)
                        if (
                            characters > config.max_characters
                            or len(elements) > config.max_elements
                        ):
                            raise IngestionError("resource_limit")
            if not elements:
                raise IngestionError("ocr_required")
            return ParsedResult(pages=pages, elements=elements)
