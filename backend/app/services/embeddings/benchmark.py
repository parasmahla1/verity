"""Measure local embedding work for both native chunk sets on one active snapshot."""

import argparse
import json
import platform
from importlib.metadata import version
from time import perf_counter
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.chunking.types import STRATEGIES
from app.core.config import Settings
from app.db.session import create_database_engine
from app.embedding.assets import ModelUnavailable, model_directory
from app.embedding.profile import BGE
from app.embedding.provider import EmbeddingProvider, provider
from app.models.chunks import ChunkSet, DocumentChunk
from app.models.documents import Document, StorageStatus
from app.models.ingestion import ParsedDocument
from app.services.chunking.jobs import native_defaults
from app.services.embeddings.jobs import eligible
from app.services.embeddings.runner import Input, batches, compute, verify_inputs


def measure(
    inputs: list[Input], engine: EmbeddingProvider, batch_sizes: list[int], max_tokens: int
) -> list[dict]:
    runs = []
    for batch_size in batch_sizes:
        cache = {}
        for state in ("empty", "warm"):
            load_before = getattr(engine, "load_ms", 0)
            start = perf_counter()
            verify_inputs(engine, inputs)
            validated = perf_counter()
            computed = sum(
                compute(batch, engine, cache) for batch in batches(inputs, batch_size, max_tokens)
            )
            elapsed = (perf_counter() - start) * 1000
            load = getattr(engine, "load_ms", 0) - load_before
            runs.append(
                {
                    "batch_size": batch_size,
                    "cache": state,
                    "chunk_count": len(inputs),
                    "total_input_tokens": sum(item.tokens for item in inputs),
                    "maximum_input_tokens": max(item.tokens for item in inputs),
                    "model_load_ms": round(load, 2),
                    "token_validation_ms": round((validated - start) * 1000, 2),
                    "inference_ms": round(max(elapsed - load - (validated - start) * 1000, 0), 2),
                    "total_ms": round(elapsed, 2),
                    "computed": computed,
                    "cache_hits": len(inputs) - computed,
                    "cache_hit_rate": round(1 - computed / len(inputs), 4),
                    "chunks_per_second": round(len(inputs) * 1000 / max(elapsed, 0.01), 2),
                }
            )
    return runs


def compare(
    db: Session, settings: Settings, workspace_id: UUID, document_id: UUID, batch_sizes: list[int]
) -> dict | None:
    with db.begin():
        parsed = db.scalar(
            select(ParsedDocument)
            .join(
                Document,
                and_(
                    Document.id == ParsedDocument.document_id,
                    Document.workspace_id == ParsedDocument.workspace_id,
                ),
            )
            .where(
                ParsedDocument.document_id == document_id,
                ParsedDocument.workspace_id == workspace_id,
                Document.storage_status == StorageStatus.UPLOADED,
            )
        )
        if parsed is None:
            return None
        configurations = []
        for strategy in STRATEGIES:
            config = native_defaults(settings, strategy)
            chunk_set = db.get(ChunkSet, config.set_id(parsed.id))
            if (
                chunk_set is None
                or not eligible(chunk_set)
                or (chunk_set.chunk_count > settings.embedding_max_chunks)
            ):
                return None
            source = db.execute(
                select(DocumentChunk.id, DocumentChunk.text, DocumentChunk.token_count)
                .where(DocumentChunk.chunk_set_id == chunk_set.id)
                .order_by(DocumentChunk.ordinal)
            ).all()
            if len(source) != chunk_set.chunk_count:
                return None
            configurations.append((config, [Input(*row) for row in source]))
        identity = str(parsed.id)
    engine = provider(model_directory(), settings.embedding_cpu_threads)
    return {
        "profile": BGE.model_dump(mode="json"),
        "profile_hash": BGE.fingerprint,
        "parsed_document_id": identity,
        "device": "cpu",
        "cpu_threads": settings.embedding_cpu_threads,
        "platform": platform.platform(),
        "torch": version("torch"),
        "transformers": version("transformers"),
        "strategies": {
            config.strategy: {
                "configuration": config.model_dump(mode="json"),
                "configuration_hash": config.fingerprint,
                "runs": measure(source, engine, batch_sizes, settings.embedding_batch_tokens),
            }
            for config, source in configurations
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", required=True, type=UUID)
    parser.add_argument("--document-id", required=True, type=UUID)
    parser.add_argument("--batch-size", type=int, choices=range(1, 33), action="append")
    args = parser.parse_args()
    settings = Settings()
    engine = create_database_engine(settings)
    try:
        with Session(engine) as db:
            result = compare(
                db, settings, args.workspace_id, args.document_id, args.batch_size or [8, 16]
            )
    except (ModelUnavailable, ValueError):
        parser.exit(1, "The local model or native chunk sets are unavailable or incompatible.\n")
    finally:
        engine.dispose()
    if result is None:
        parser.exit(1, "Both current native chunk sets must complete before benchmarking.\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
