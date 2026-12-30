import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from hashlib import sha256
from time import perf_counter
from uuid import UUID

from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.embedding.assets import ModelUnavailable, model_directory
from app.embedding.profile import BGE
from app.embedding.provider import (
    EmbeddingProvider,
    InputTooLong,
    InvalidVector,
    provider,
    unit_vector,
)
from app.models.chunks import ChunkSet, DocumentChunk
from app.models.embeddings import ChunkEmbedding, EmbeddingProfile, EmbeddingSet
from app.services.embeddings.jobs import Claim, claim_set, eligible, publish, record_failure

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Input:
    id: UUID
    text: str
    tokens: int

    @property
    def digest(self) -> str:
        return sha256(self.text.encode()).hexdigest()


def batches(inputs: Iterable[Input], size: int, max_tokens: int) -> Iterator[list[Input]]:
    batch = []
    width = 0
    for item in inputs:
        if batch and (
            len(batch) >= size or (len(batch) + 1) * max(width, item.tokens) > max_tokens
        ):
            yield batch
            batch, width = [], 0
        batch.append(item)
        width = max(width, item.tokens)
    if batch:
        yield batch


def cache_lookup(
    db: Session, workspace: UUID, profile_id: UUID, keys: set[str]
) -> dict[str, tuple[list[float], int]]:
    with db.begin():
        rows = db.execute(
            select(
                ChunkEmbedding.input_hash,
                ChunkEmbedding.embedding,
                ChunkEmbedding.input_token_count,
            )
            .join(EmbeddingSet, EmbeddingSet.id == ChunkEmbedding.embedding_set_id)
            .where(
                ChunkEmbedding.workspace_id == workspace,
                ChunkEmbedding.profile_id == profile_id,
                ChunkEmbedding.input_hash.in_(keys),
                EmbeddingSet.status == "completed",
            )
            .distinct(ChunkEmbedding.input_hash)
            .order_by(ChunkEmbedding.input_hash, ChunkEmbedding.embedding_set_id)
        ).all()
    return {key: (unit_vector(vector), tokens) for key, vector, tokens in rows}


def compute(
    batch: list[Input], engine: EmbeddingProvider, cache: dict[str, tuple[list[float], int]]
) -> int:
    missing = {item.digest: item for item in batch if item.digest not in cache}
    computed = engine.embed_documents([item.text for item in missing.values()]) if missing else []
    if len(computed) != len(missing):
        raise InvalidVector("The model returned an incomplete batch.")
    for (key, item), result in zip(missing.items(), computed, strict=True):
        if (
            result.input_token_count != item.tokens
            or result.model_identifier != BGE.model
            or result.model_revision != BGE.revision
        ):
            raise InvalidVector("The embedding does not match its input or profile.")
        cache[key] = (unit_vector(result.vector), result.input_token_count)
    return len(computed)


def verify_inputs(engine: EmbeddingProvider, inputs: list[Input]) -> None:
    for item in inputs:
        actual = engine.count_input_tokens(item.text)
        if actual > BGE.max_input_tokens:
            raise InputTooLong("The exact embedding input exceeds the model limit.")
        if actual != item.tokens:
            raise InvalidVector("The stored chunk token count differs from the model input.")


def generate_attempt(
    db: Session, settings: Settings, claim: Claim, engine: EmbeddingProvider
) -> str:
    start = perf_counter()
    if claim.expected > settings.embedding_max_chunks:
        return "resource_limit"
    with db.begin():
        model = db.get(EmbeddingProfile, claim.profile_id)
        source = db.scalar(
            select(ChunkSet).where(
                ChunkSet.id == claim.chunk_set_id,
                ChunkSet.workspace_id == claim.workspace_id,
            )
        )
        if source is None:
            return "superseded"
        if (
            model is None
            or model.configuration_hash != BGE.fingerprint
            or (engine.get_profile() != BGE or model.configuration != BGE.model_dump(mode="json"))
        ):
            raise ModelUnavailable("The configured embedding profile is unavailable.")
        if not eligible(source) or source.chunk_count != claim.expected:
            raise InvalidVector("The chunk set is incompatible with the embedding profile.")
        inputs = [
            Input(chunk_id, text, count)
            for chunk_id, text, count in db.execute(
                select(DocumentChunk.id, DocumentChunk.text, DocumentChunk.token_count)
                .where(DocumentChunk.chunk_set_id == source.id)
                .order_by(DocumentChunk.ordinal)
                .limit(settings.embedding_max_chunks + 1)
            )
        ]
    if len(inputs) != claim.expected:
        raise InvalidVector("The source chunk set is incomplete.")
    timed = perf_counter()
    verify_inputs(engine, inputs)
    token_ms = (perf_counter() - timed) * 1000
    timed = perf_counter()
    cache = cache_lookup(db, claim.workspace_id, claim.profile_id, {item.digest for item in inputs})
    cache_ms = (perf_counter() - timed) * 1000
    original_load_ms = getattr(engine, "load_ms", 0)
    timed = perf_counter()
    computed = sum(
        compute(batch, engine, cache)
        for batch in batches(inputs, settings.embedding_batch_size, settings.embedding_batch_tokens)
    )
    load_ms = getattr(engine, "load_ms", 0) - original_load_ms
    inference_ms = max(0, (perf_counter() - timed) * 1000 - load_ms)
    rows = []
    for item in inputs:
        vector, tokens = cache[item.digest]
        if tokens != item.tokens:
            raise InvalidVector("The cached vector does not match the model input.")
        rows.append(
            dict(
                embedding_set_id=claim.id,
                chunk_id=item.id,
                workspace_id=claim.workspace_id,
                chunk_set_id=claim.chunk_set_id,
                profile_id=claim.profile_id,
                input_hash=item.digest,
                input_token_count=tokens,
                embedding=vector,
            )
        )
    metrics = {
        "model_load_ms": round(load_ms, 2),
        "token_validation_ms": round(token_ms, 2),
        "cache_lookup_ms": round(cache_ms, 2),
        "inference_ms": round(inference_ms, 2),
        "total_ms": round((perf_counter() - start) * 1000, 2),
        "cache_hits": len(inputs) - computed,
        "computed_count": computed,
        "cache_hit_rate": round((len(inputs) - computed) / len(inputs), 4),
        "total_input_tokens": sum(item.tokens for item in inputs),
        "maximum_input_tokens": max(item.tokens for item in inputs),
        "batch_size": settings.embedding_batch_size,
        "cpu_threads": settings.embedding_cpu_threads,
    }
    return "completed" if publish(db, claim, rows, metrics) else "superseded"


def run(
    db: Session, settings: Settings, set_id: UUID, engine: EmbeddingProvider | None = None
) -> str:
    try:
        claim = claim_set(db, settings, set_id)
    except (SoftTimeLimitExceeded, SQLAlchemyError):
        logger.warning(
            "Embedding claim could not be confirmed",
            extra={"fields": {"embedding_set_id": str(set_id)}},
        )
        return "unconfirmed"
    if claim is None:
        return "skipped"
    try:
        result = generate_attempt(
            db,
            settings,
            claim,
            engine or provider(model_directory(), settings.embedding_cpu_threads),
        )
        if result != "resource_limit":
            return result
        code, retryable = result, False
    except ModelUnavailable:
        code, retryable = "model_unavailable", False
    except InputTooLong:
        code, retryable = "input_too_long", False
    except (InvalidVector, IntegrityError, ValueError):
        code, retryable = "invalid_output", False
    except SoftTimeLimitExceeded:
        code, retryable = "worker_interrupted", True
    except SQLAlchemyError:
        code, retryable = "database_unavailable", True
    except (MemoryError, RuntimeError):
        code, retryable = "resource_limit", False
    try:
        return (
            code if record_failure(db, settings, claim, code, retryable=retryable) else "superseded"
        )
    except (SoftTimeLimitExceeded, SQLAlchemyError):
        logger.warning(
            "Embedding outcome could not be confirmed",
            extra={"fields": {"embedding_set_id": str(set_id)}},
        )
        return "unconfirmed"
