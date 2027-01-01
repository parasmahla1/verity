from dataclasses import dataclass
from hashlib import sha256
from json import dumps
from time import perf_counter
from typing import Literal
from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, bindparam, func, select, text
from sqlalchemy.orm import Session

from app.chunking.types import Strategy
from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.embedding.profile import BGE
from app.embedding.provider import unit_vector
from app.models.chunks import ChunkSet, ChunkStatus, DocumentChunk
from app.models.documents import Document, StorageStatus
from app.models.embeddings import ChunkEmbedding, EmbeddingSet
from app.models.ingestion import ParsedDocument
from app.reranking.assets import INPUT_POLICY, MODEL, REVISION
from app.services.chunking.jobs import native_defaults

Mode = Literal["exact", "approximate"]
RetrievalStrategy = Literal["semantic", "lexical", "hybrid", "hybrid_reranked"]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=1, max_length=4000)
    scope: Literal["workspace", "selected_documents"] = "workspace"
    document_ids: list[UUID] = Field(default_factory=list, max_length=50)
    mode: Mode | None = None
    strategy: Strategy | None = None
    retrieval_strategy: RetrievalStrategy | None = None
    top_k: int | None = Field(default=None, ge=1, le=30)

    @model_validator(mode="after")
    def check_scope(self):
        if (self.scope == "selected_documents") != bool(self.document_ids):
            raise ValueError("Select at least one document for a document-scoped question.")
        if len(set(self.document_ids)) != len(self.document_ids):
            raise ValueError("Document IDs must be unique.")
        if "\x00" in self.question:
            raise ValueError("Question contains an invalid control character.")
        return self


class QuestionRequest(SearchRequest):
    request_id: UUID
    verification_mode: Literal["disabled", "strict"] | None = None


class PipelineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    strategy: Literal["lexical", "hybrid", "hybrid_reranked"]
    lexical_language: Literal["pg_catalog.english"] = "pg_catalog.english"
    lexical_query_policy: Literal["nfkc-english-or-v1"] = "nfkc-english-or-v1"
    lexical_max_terms: Literal[32] = 32
    lexical_ranking: Literal["ts_rank_cd/0"] = "ts_rank_cd/0"
    lexical_candidate_k: int
    semantic_candidate_k: int | None = None
    fusion_candidate_k: int | None = None
    rrf_k: int | None = None
    reranker_model: Literal[MODEL] | None = None
    reranker_revision: Literal[REVISION] | None = None
    reranker_input_policy: Literal[INPUT_POLICY] | None = None
    reranker_max_windows: int | None = None
    reranker_max_pairs: int | None = None


class RetrievalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Mode
    strategy: Strategy
    chunk_configuration_hash: str
    embedding_profile_id: UUID
    top_k: int = Field(ge=1, le=30)
    context_token_budget: int = Field(ge=2048, le=96000)
    max_question_length: int = Field(ge=32, le=4000)
    ef_search: int = Field(ge=1, le=1000)
    version: Literal[1] = 1
    pipeline: PipelineConfig | None = None

    @model_validator(mode="after")
    def verify_profile(self):
        if self.embedding_profile_id != BGE.id:
            raise ValueError("Unsupported embedding profile.")
        return self

    @property
    def fingerprint(self):
        return sha256(dumps(self.record(), sort_keys=True).encode()).hexdigest()

    def record(self) -> dict:
        return self.model_dump(mode="json", exclude_none=True)

    @property
    def retrieval_strategy(self) -> RetrievalStrategy:
        return self.pipeline.strategy if self.pipeline else "semantic"


def configure(settings: Settings, request: SearchRequest) -> RetrievalConfig:
    if len(request.question) > settings.retrieval_max_question_length:
        raise ApplicationError(422, "question_too_long", "Shorten the question and try again.")
    top_k = request.top_k or settings.retrieval_default_top_k
    if top_k > settings.retrieval_max_top_k:
        raise ApplicationError(422, "top_k_too_high", "Top-K exceeds the configured maximum.")
    strategy = request.strategy or settings.retrieval_default_strategy
    profile = request.retrieval_strategy or settings.retrieval_default_profile
    pipeline = None
    if profile == "lexical":
        if request.mode == "approximate":
            raise ApplicationError(
                422, "invalid_retrieval_profile", "Keyword search uses no vector index."
            )
        pipeline = PipelineConfig(strategy=profile, lexical_candidate_k=top_k)
    elif profile != "semantic":
        if request.top_k is None:
            top_k = min(top_k, settings.retrieval_fusion_candidate_k)
        if top_k > settings.retrieval_fusion_candidate_k:
            raise ApplicationError(
                422, "top_k_too_high", "Top-K exceeds the configured fusion pool."
            )
        reranked = profile == "hybrid_reranked"
        pipeline = PipelineConfig(
            strategy=profile,
            lexical_candidate_k=settings.retrieval_lexical_candidate_k,
            semantic_candidate_k=settings.retrieval_semantic_candidate_k,
            fusion_candidate_k=settings.retrieval_fusion_candidate_k,
            rrf_k=settings.retrieval_rrf_k,
            reranker_model=MODEL if reranked else None,
            reranker_revision=REVISION if reranked else None,
            reranker_input_policy=INPUT_POLICY if reranked else None,
            reranker_max_windows=settings.reranker_max_windows_per_candidate if reranked else None,
            reranker_max_pairs=settings.reranker_max_total_pairs if reranked else None,
        )
    return RetrievalConfig(
        mode="exact" if profile == "lexical" else request.mode or settings.retrieval_default_mode,
        strategy=strategy,
        chunk_configuration_hash=native_defaults(settings, strategy).fingerprint,
        embedding_profile_id=BGE.id,
        top_k=top_k,
        context_token_budget=settings.retrieval_context_token_budget,
        max_question_length=settings.retrieval_max_question_length,
        ef_search=settings.retrieval_hnsw_ef_search,
        pipeline=pipeline,
    )


@dataclass(frozen=True)
class Source:
    chunk_id: UUID
    document_id: UUID
    document_name: str
    parsed_document_id: UUID
    chunk_set_id: UUID
    parser_name: str
    parser_version: str
    text: str
    token_count: int
    page_start: int | None
    page_end: int | None
    section_path: list[str]
    source_segments: list[dict]
    mapping_quality: str
    distance: float | None
    rank: int

    @property
    def similarity(self) -> float | None:
        return None if self.distance is None else 1.0 - self.distance


def eligible_sets(workspace: UUID, config: RetrievalConfig, ids: list[UUID]):
    statement = (
        select(
            EmbeddingSet.id.label("set_id"),
            ChunkSet.id.label("chunk_set_id"),
            Document.id.label("document_id"),
            EmbeddingSet.expected_chunk_count.label("chunk_count"),
        )
        .select_from(Document)
        .join(
            ParsedDocument,
            and_(
                ParsedDocument.workspace_id == Document.workspace_id,
                ParsedDocument.document_id == Document.id,
            ),
        )
        .join(
            ChunkSet,
            and_(
                ChunkSet.parsed_document_id == ParsedDocument.id,
                ChunkSet.workspace_id == workspace,
                ChunkSet.status == ChunkStatus.COMPLETED,
                ChunkSet.configuration_hash == config.chunk_configuration_hash,
                ChunkSet.strategy == config.strategy,
            ),
        )
        .join(
            EmbeddingSet,
            and_(
                EmbeddingSet.workspace_id == workspace,
                EmbeddingSet.chunk_set_id == ChunkSet.id,
                EmbeddingSet.profile_id == config.embedding_profile_id,
                EmbeddingSet.status == "completed",
                EmbeddingSet.expected_chunk_count == ChunkSet.chunk_count,
            ),
        )
        .where(
            Document.workspace_id == workspace, Document.storage_status == StorageStatus.UPLOADED
        )
    )
    return statement.where(Document.id.in_(ids)) if ids else statement


def scope_counts(db: Session, workspace: UUID, config: RetrievalConfig, ids: list[UUID]):
    documents = select(func.count()).select_from(Document).where(Document.workspace_id == workspace)
    if ids:
        documents = documents.where(Document.id.in_(ids))
    corpus = eligible_sets(workspace, config, ids).subquery()
    total, indexed, chunks = db.execute(
        select(
            documents.scalar_subquery(),
            func.count(func.distinct(corpus.c.document_id)),
            func.coalesce(func.sum(corpus.c.chunk_count), 0),
        )
    ).one()
    if ids and total != len(ids):
        raise ApplicationError(
            404, "scope_not_found", "One or more selected documents were not found."
        )
    if ids and indexed != total:
        raise ApplicationError(
            409,
            "scope_not_indexed",
            "Some selected documents have not finished the requested indexing.",
        )
    return int(indexed), int(total - indexed), int(chunks)


def order_query(
    workspace: UUID,
    config: RetrievalConfig,
    ids: list[UUID],
    *,
    approximate: bool,
    candidate_k: int | None = None,
):
    # The exact CTE materializes every eligible distance before its outer top-N sort.
    # ANN keeps the pgvector operator directly in ORDER BY for the first top-N scan.
    vector = bindparam("query_vector", type_=VECTOR(BGE.dimensions))
    distance = ChunkEmbedding.embedding.cosine_distance(vector).label("distance")
    eligible = eligible_sets(workspace, config, ids).subquery()
    limit = candidate_k or config.top_k
    candidates = select(
        ChunkEmbedding.chunk_id,
        ChunkEmbedding.chunk_set_id,
        distance,
    ).where(
        ChunkEmbedding.workspace_id == workspace,
        ChunkEmbedding.profile_id == config.embedding_profile_id,
        ChunkEmbedding.embedding_set_id.in_(select(eligible.c.set_id)),
    )
    if approximate:
        candidates = candidates.order_by(distance).limit(limit)
    ranked = candidates.cte("distances").prefix_with("MATERIALIZED", dialect="postgresql")
    best = select(ranked).order_by(ranked.c.distance, ranked.c.chunk_id).limit(limit).subquery()
    return (
        select(DocumentChunk, ChunkSet, ParsedDocument, Document, best.c.distance)
        .select_from(best)
        .join(
            DocumentChunk,
            and_(
                DocumentChunk.id == best.c.chunk_id,
                DocumentChunk.chunk_set_id == best.c.chunk_set_id,
            ),
        )
        .join(ChunkSet, ChunkSet.id == DocumentChunk.chunk_set_id)
        .join(ParsedDocument, ParsedDocument.id == ChunkSet.parsed_document_id)
        .join(Document, Document.id == ChunkSet.document_id)
        .order_by(best.c.distance, best.c.chunk_id)
    )


def index_plan(db: Session, statement, vector: list[float]) -> bool:
    # The SQL is compiled from fixed SQLAlchemy expressions and validated parameter values.
    # Plan checks avoid reporting an exact planner fallback as HNSW.
    compiled = statement.params(query_vector=vector).compile(
        dialect=db.get_bind().dialect,
        compile_kwargs={"literal_binds": True},
    )
    result = db.execute(text("EXPLAIN (FORMAT JSON) " + str(compiled))).scalar_one()
    return "ix_chunk_embedding_cosine" in dumps(result)


def retrieve(
    db: Session,
    workspace: UUID,
    config: RetrievalConfig,
    ids: list[UUID],
    vector: list[float],
    *,
    candidate_k: int | None = None,
    counts: tuple[int, int, int] | None = None,
):
    started = perf_counter()
    vector = unit_vector(vector)
    indexed, excluded, count = (
        counts if counts is not None else scope_counts(db, workspace, config, ids)
    )
    limit = candidate_k or config.top_k
    metrics = {
        "eligible_documents": indexed,
        "excluded_documents": excluded,
        "eligible_chunks": count,
        "requested_mode": config.mode,
        "actual_mode": "exact",
        "fallback_reason": None,
    }
    records = []
    if count:
        if config.mode == "approximate":
            db.execute(select(func.set_config("hnsw.ef_search", str(config.ef_search), True)))
            db.execute(select(func.set_config("hnsw.iterative_scan", "strict_order", True)))
            db.execute(text("SET LOCAL enable_sort = off"))
            db.execute(text("SET LOCAL enable_seqscan = off"))
            ann = order_query(workspace, config, ids, approximate=True, candidate_k=limit)
            if index_plan(db, ann, vector):
                records = db.execute(ann, {"query_vector": vector}).all()
                if len(records) >= min(limit, count):
                    metrics["actual_mode"] = "approximate"
                else:
                    metrics["fallback_reason"] = "underfilled"
            else:
                metrics["fallback_reason"] = "planner"
            db.execute(text("SET LOCAL enable_sort = on"))
            db.execute(text("SET LOCAL enable_seqscan = on"))
        if metrics["actual_mode"] == "exact":
            exact = order_query(workspace, config, ids, approximate=False, candidate_k=limit)
            records = db.execute(exact, {"query_vector": vector}).all()
    chunks = [
        source_from_row(
            chunk, chunk_set, parsed, document, rank, min(2.0, max(0.0, float(distance)))
        )
        for rank, (chunk, chunk_set, parsed, document, distance) in enumerate(records, 1)
    ]
    metrics["retrieval_ms"] = round((perf_counter() - started) * 1000, 2)
    metrics["candidate_count"] = len(chunks)
    return chunks, metrics


def source_from_row(chunk, chunk_set, parsed, document, rank: int, distance: float | None):
    return Source(
        chunk.id,
        document.id,
        document.name,
        parsed.id,
        chunk_set.id,
        parsed.parser_name,
        parsed.parser_version,
        chunk.text,
        chunk.token_count,
        chunk.page_start,
        chunk.page_end,
        chunk.section_path,
        chunk.source_segments,
        chunk.mapping_quality,
        distance,
        rank,
    )
