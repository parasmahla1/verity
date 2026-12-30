from datetime import datetime
from math import isfinite
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.documents import IngestionStatus
from app.models.ingestion import JobStatus

Provider = Literal["pymupdf", "docling"]
Box = tuple[float, float, float, float]
COORDINATES = "pdf_crop_top_left_unrotated_pt"
FORMAT_VERSION = 1


class ParserConfig(BaseModel):
    provider: Provider
    model_revisions: dict[str, str] = Field(default_factory=dict)
    max_pages: int = Field(ge=1, le=300)
    max_characters: int = Field(ge=1, le=3_000_000)
    max_elements: int = Field(ge=1, le=30_000)
    timeout_seconds: int = Field(ge=1, le=300)
    memory_mib: int = Field(ge=128, le=16384)
    max_file_bytes: int = Field(ge=64, le=100 * 1024 * 1024)


class PageGeometry(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    page_number: int = Field(gt=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    rotation: Literal[0, 90, 180, 270]
    media_box: Box
    crop_box: Box
    rotation_matrix: tuple[float, float, float, float, float, float]


class Region(BaseModel):
    page_number: int = Field(gt=0)
    bounding_box: Box
    text_start: int = Field(ge=0)
    text_end: int = Field(gt=0)
    mapping: Literal["exact", "approximate"]
    coordinate_system: Literal["pdf_crop_top_left_unrotated_pt"] = COORDINATES


class Element(BaseModel):
    element_type: Literal[
        "title",
        "heading",
        "paragraph",
        "list_item",
        "table",
        "caption",
        "header",
        "footer",
        "unknown",
    ]
    source_text: str = Field(min_length=1)
    section_path: list[str] = Field(default_factory=list, max_length=16)
    page_numbers: list[int] = Field(default_factory=list)
    source_regions: list[Region] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)


def valid_box(box: Box, width: float, height: float) -> bool:
    x0, y0, x1, y1 = box
    return all(isfinite(x) for x in box) and 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height


class ParsedResult(BaseModel):
    pages: list[PageGeometry] = Field(min_length=1)
    elements: list[Element] = Field(min_length=1)

    @model_validator(mode="after")
    def geometry_and_offsets(self) -> Self:
        for expected, page in enumerate(self.pages, 1):
            if page.page_number != expected:
                raise ValueError("Pages must be contiguous and one-based")
        pages = {page.page_number: page for page in self.pages}
        for element in self.elements:
            if not set(element.page_numbers) <= pages.keys():
                raise ValueError("Invalid element page reference")
            for region in element.source_regions:
                page = pages.get(region.page_number)
                if (
                    page is None
                    or region.page_number not in element.page_numbers
                    or not valid_box(region.bounding_box, page.width, page.height)
                    or not region.text_start < region.text_end <= len(element.source_text)
                ):
                    raise ValueError("Invalid source geometry or text offsets")
        return self


class JobView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: JobStatus
    attempt_count: int
    max_attempts: int
    parser_name: str
    parser_version: str
    failure_code: str | None
    failure_message: str | None
    available_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class ParsedSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID

    ingestion_job_id: UUID
    parser_name: str
    parser_version: str
    page_count: int
    element_count: int
    character_count: int
    representation_version: int
    created_at: datetime


class IngestionView(BaseModel):
    ingestion_status: IngestionStatus
    latest_job: JobView | None
    parsed: ParsedSummary | None
