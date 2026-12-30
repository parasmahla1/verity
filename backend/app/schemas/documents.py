from datetime import datetime
from typing import Annotated
from unicodedata import category, normalize
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from app.models.documents import IngestionStatus, StorageStatus

Filename = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class DocumentRename(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Filename

    @field_validator("name")
    @classmethod
    def valid_display_name(cls, value: str) -> str:
        if any(category(char).startswith("C") for char in value):
            raise ValueError("The display name contains unsupported characters")
        return normalize("NFC", value)


class DocumentView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    uploaded_by: UUID
    name: str
    original_filename: str
    content_type: str
    size_bytes: int
    storage_status: StorageStatus
    ingestion_status: IngestionStatus
    ingestion_failure_code: str | None
    failure_code: str | None
    created_at: datetime
    updated_at: datetime
    uploaded_at: datetime | None


class DocumentPage(BaseModel):
    items: list[DocumentView]
    page: int
    page_size: int
    has_more: bool
