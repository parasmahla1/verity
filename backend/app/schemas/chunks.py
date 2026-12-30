from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.chunking.types import Quality, Segment, Strategy


class ChunkSetView(BaseModel):
    id: UUID | None = None
    strategy: Strategy
    status: Literal["missing", "pending", "processing", "retry_wait", "completed", "failed"]
    configuration_hash: str
    strategy_version: int
    tokenizer_name: str
    tokenizer_version: str
    chunk_count: int = 0
    total_token_count: int = 0
    average_token_count: float = 0
    max_token_count: int = 0
    attempt_count: int = 0
    started_at: datetime | None = None
    completed_at: datetime | None = None
    available_at: datetime | None = None
    failure_code: str | None = None
    failure_message: str | None = None


class ChunkingView(BaseModel):
    parsed_document_id: UUID | None
    strategies: list[ChunkSetView]


class ChunkSetPage(BaseModel):
    parsed_document_id: UUID | None
    items: list[ChunkSetView]
    page: int
    has_next: bool


class ChunkView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ordinal: int
    text: str
    token_count: int
    character_count: int
    page_start: int | None
    page_end: int | None
    page_numbers: list[int]
    section_path: list[str]
    element_types: list[str]
    mapping_quality: Quality
    source_segments: list[Segment]
    details: dict


class ChunkPage(BaseModel):
    parsed_document_id: UUID
    chunk_set_id: UUID
    items: list[ChunkView]
    page: int
    page_size: int
    total: int
