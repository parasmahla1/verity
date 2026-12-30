from dataclasses import dataclass, field
from hashlib import sha256
from json import dumps
from typing import Literal, Protocol, Self
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.chunking.tokenizer import TOKENIZER_NAME, TOKENIZER_VERSION, VOCAB_HASH
from app.embedding.profile import INPUT_LIMIT, TOKENIZER, TOKENIZER_HASH, TOKENIZERS_VERSION

Strategy = Literal["fixed", "structure"]
Quality = Literal["exact", "approximate", "unavailable"]
Role = Literal["primary", "context", "separator"]
STRATEGIES: tuple[Strategy, ...] = ("fixed", "structure")


class ChunkingConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy: Strategy
    strategy_version: Literal[1] = 1
    tokenizer_name: Literal["cl100k_base", "bge-small-en-v1.5"] = TOKENIZER_NAME
    tokenizer_version: Literal["0.12.0", "0.23.3"] = TOKENIZER_VERSION
    vocabulary_sha256: str = Field(default=VOCAB_HASH, pattern="^[0-9a-f]{64}$")
    target_chunk_tokens: int = Field(default=480, ge=8, le=2048)
    max_chunk_tokens: int = Field(default=480, ge=8, le=2048)
    overlap_tokens: int = Field(default=64, ge=0, le=512)
    minimum_preferred_chunk_tokens: int = Field(default=64, ge=1, le=2048)
    include_heading_context: bool = False
    normalisation_version: Literal["source-v1"] = "source-v1"

    @model_validator(mode="after")
    def budgets(self) -> Self:
        if not (
            self.overlap_tokens < self.target_chunk_tokens <= self.max_chunk_tokens
            and self.minimum_preferred_chunk_tokens <= self.target_chunk_tokens
        ):
            raise ValueError("Require overlap < target <= maximum and preferred minimum <= target")
        if self.strategy == "fixed" and self.include_heading_context:
            raise ValueError("Heading context is available for the structure strategy")
        expected = (
            (TOKENIZERS_VERSION, TOKENIZER_HASH)
            if self.tokenizer_name == TOKENIZER
            else (TOKENIZER_VERSION, VOCAB_HASH)
        )
        if (self.tokenizer_version, self.vocabulary_sha256) != expected:
            raise ValueError("Tokenizer runtime and vocabulary must match the pinned identity")
        if self.tokenizer_name == TOKENIZER and self.max_chunk_tokens > INPUT_LIMIT:
            raise ValueError("BGE chunk maximum exceeds its total model input limit")
        return self

    @property
    def fingerprint(self) -> str:
        values = dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return sha256(values.encode()).hexdigest()

    def set_id(self, parsed_id: UUID) -> UUID:
        return uuid5(parsed_id, self.fingerprint)


@dataclass(frozen=True)
class Region:
    page_number: int
    bounding_box: tuple[float, float, float, float]
    text_start: int
    text_end: int
    coordinate_system: str
    mapping: Literal["exact", "approximate"]


@dataclass(frozen=True)
class Element:
    ordinal: int
    text: str
    kind: str = "unknown"
    section: tuple[str, ...] = ()
    pages: tuple[int, ...] = ()
    regions: tuple[Region, ...] = ()
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ParsedInput:
    id: UUID
    elements: tuple[Element, ...]


@dataclass(frozen=True)
class Segment:
    chunk_text_start: int
    chunk_text_end: int
    role: Role
    parsed_element_ordinal: int | None = None
    element_text_start: int | None = None
    element_text_end: int | None = None
    page_numbers: tuple[int, ...] = ()
    source_regions: tuple[Region, ...] = ()
    mapping_quality: Quality = "unavailable"


@dataclass(frozen=True)
class Chunk:
    id: UUID
    ordinal: int
    text: str
    content_hash: str
    token_count: int
    page_numbers: tuple[int, ...]
    section_path: tuple[str, ...]
    element_types: tuple[str, ...]
    source_segments: tuple[Segment, ...]
    mapping_quality: Quality
    metadata: dict


class ChunkingStrategy(Protocol):
    def generate(
        self, document: ParsedInput, config: ChunkingConfig, max_count: int
    ) -> list[Chunk]: ...


class ChunkingLimit(RuntimeError):
    pass
