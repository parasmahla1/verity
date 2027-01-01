from dataclasses import dataclass, replace
from time import perf_counter
from unicodedata import normalize
from uuid import UUID

from sqlalchemy import Text, bindparam, cast, func, select, text
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.models.chunks import ChunkSet, DocumentChunk
from app.models.documents import Document
from app.models.ingestion import ParsedDocument
from app.reranking.model import ScoredBatch
from app.services.research.retrieval import (
    RetrievalConfig,
    Source,
    eligible_sets,
    retrieve,
    scope_counts,
    source_from_row,
)

LEXICAL_QUERY = text("""
    SELECT string_agg(
        array_to_tsvector(ARRAY[term])::text, ' | ' ORDER BY term COLLATE "C"
    )::tsquery
    FROM (
        SELECT term
        FROM unnest(tsvector_to_array(to_tsvector('pg_catalog.english'::regconfig, :question)))
            AS terms(term)
        ORDER BY term COLLATE "C"
        LIMIT :term_limit
    ) bounded
""")


@dataclass(frozen=True)
class Ranking:
    semantic_rank: int | None = None
    lexical_rank: int | None = None
    lexical_score: float | None = None
    fusion_rank: int | None = None
    fusion_score: float | None = None
    reranker_rank: int | None = None
    reranker_score: float | None = None
    reranker_input_tokens: int | None = None
    reranker_window_count: int | None = None
    full_passage_evaluated: bool | None = None
    final_rank: int | None = None


@dataclass(frozen=True)
class Candidate:
    source: Source
    ranking: Ranking


@dataclass(frozen=True)
class RankedPool:
    candidates: list[Candidate]
    pool: list[Candidate]
    metrics: dict


@dataclass(frozen=True)
class RetrievalResult:
    final: list[Source]
    candidates: list[Candidate]
    metrics: dict


def elapsed(start: float) -> float:
    return round((perf_counter() - start) * 1000, 2)


def lexical_query(db: Session, question: str, term_limit: int) -> str | None:
    # PostgreSQL normalizes and quotes each surviving lexeme; only this code supplies OR syntax.
    return db.scalar(
        LEXICAL_QUERY, {"question": normalize("NFKC", question), "term_limit": term_limit}
    )


def lexical_statement(workspace: UUID, config: RetrievalConfig, ids: list[UUID], limit: int):
    corpus = eligible_sets(workspace, config, ids).subquery()
    query = cast(bindparam("lexical_query", type_=Text), TSQUERY)
    score = func.ts_rank_cd(DocumentChunk.search_vector, query, 0).label("score")
    return (
        select(DocumentChunk, ChunkSet, ParsedDocument, Document, score)
        .select_from(DocumentChunk)
        .join(corpus, corpus.c.chunk_set_id == DocumentChunk.chunk_set_id)
        .join(ChunkSet, ChunkSet.id == DocumentChunk.chunk_set_id)
        .join(ParsedDocument, ParsedDocument.id == ChunkSet.parsed_document_id)
        .join(Document, Document.id == corpus.c.document_id)
        .where(DocumentChunk.search_vector.bool_op("@@")(query))
        .order_by(score.desc(), DocumentChunk.id)
        .limit(limit)
    )


def lexical_retrieve(
    db: Session, workspace: UUID, config: RetrievalConfig, ids: list[UUID], question: str
):
    policy = config.pipeline
    assert policy is not None
    start = perf_counter()
    query = lexical_query(db, question, policy.lexical_max_terms)
    query_ms = elapsed(start)
    start = perf_counter()
    rows = (
        []
        if query is None
        else db.execute(
            lexical_statement(workspace, config, ids, policy.lexical_candidate_k),
            {"lexical_query": query},
        ).all()
    )
    return [
        Candidate(
            source_from_row(chunk, chunk_set, parsed, doc, rank, None),
            Ranking(lexical_rank=rank, lexical_score=float(score)),
        )
        for rank, (chunk, chunk_set, parsed, doc, score) in enumerate(rows, 1)
    ], {
        "lexical_query_ms": query_ms,
        "lexical_retrieval_ms": elapsed(start),
        "lexical_query_empty": query is None,
        "lexical_candidate_count": len(rows),
    }


def fuse(semantic: list[Candidate], lexical: list[Candidate], smoothing: int) -> list[Candidate]:
    by_id = {item.source.chunk_id: item for item in semantic}
    for item in lexical:
        existing = by_id.get(item.source.chunk_id)
        by_id[item.source.chunk_id] = (
            item
            if existing is None
            else replace(
                existing,
                ranking=replace(
                    existing.ranking,
                    lexical_rank=item.ranking.lexical_rank,
                    lexical_score=item.ranking.lexical_score,
                ),
            )
        )

    def rrf(item: Candidate):
        ranks = item.ranking.semantic_rank, item.ranking.lexical_rank
        return sum(1 / (smoothing + rank) for rank in ranks if rank is not None)

    ordered = sorted(by_id.values(), key=lambda item: (-rrf(item), item.source.chunk_id))
    return [
        replace(item, ranking=replace(item.ranking, fusion_rank=rank, fusion_score=rrf(item)))
        for rank, item in enumerate(ordered, 1)
    ]


def branch_metrics(config: RetrievalConfig, counts: tuple[int, int, int]) -> dict:
    strategy = config.retrieval_strategy
    return {
        "eligible_documents": counts[0],
        "excluded_documents": counts[1],
        "eligible_chunks": counts[2],
        "requested_mode": config.mode if strategy != "lexical" else None,
        "actual_mode": None,
        "fallback_reason": None,
        "requested_strategy": strategy,
        "actual_strategy": None,
        "semantic_candidate_count": 0,
        "lexical_candidate_count": 0,
        "candidate_overlap": 0,
        "fused_candidate_count": 0,
        "reranked_candidate_count": 0,
    }


def collect(
    db: Session,
    workspace: UUID,
    config: RetrievalConfig,
    ids: list[UUID],
    question: str,
    vector: list[float] | None,
) -> RankedPool:
    # The caller runs both branches on the same read snapshot.
    counts = scope_counts(db, workspace, config, ids)
    strategy = config.retrieval_strategy
    policy = config.pipeline
    metrics = branch_metrics(config, counts)
    semantic = []
    if counts[0] and strategy != "lexical":
        assert vector is not None
        try:
            sources, measured = retrieve(
                db,
                workspace,
                config,
                ids,
                vector,
                candidate_k=policy.semantic_candidate_k if policy else None,
                counts=counts,
            )
        except SQLAlchemyError:
            raise ApplicationError(
                503, "semantic_retrieval_unavailable", "Semantic search is unavailable."
            ) from None
        semantic = [Candidate(source, Ranking(semantic_rank=source.rank)) for source in sources]
        metrics |= measured | {
            "semantic_retrieval_ms": measured["retrieval_ms"],
            "semantic_candidate_count": len(semantic),
        }
    if strategy == "semantic":
        return RankedPool(semantic, semantic, metrics)
    lexical = []
    if counts[0]:
        try:
            lexical, measured = lexical_retrieve(db, workspace, config, ids, question)
        except SQLAlchemyError:
            raise ApplicationError(
                503, "lexical_retrieval_unavailable", "Keyword search is unavailable."
            ) from None
        metrics |= measured
    if strategy == "lexical":
        return RankedPool(lexical, lexical, metrics)
    assert policy is not None and policy.rrf_k is not None
    start = perf_counter()
    ranked = fuse(semantic, lexical, policy.rrf_k)
    pool = ranked[: policy.fusion_candidate_k]
    metrics |= {
        "candidate_overlap": len(semantic) + len(lexical) - len(ranked),
        "fused_candidate_count": len(pool),
        "rank_fusion_ms": elapsed(start),
    }
    return RankedPool(ranked, pool, metrics)


def finalize(config: RetrievalConfig, ranked: RankedPool, scores: ScoredBatch | None = None):
    pool = ranked.pool
    metrics = ranked.metrics.copy()
    if scores is not None:
        if len(scores.scores) != len(pool):
            raise ValueError("The reranker did not score the complete candidate pool.")
        reordered = sorted(
            zip(pool, scores.scores, strict=True),
            key=lambda pair: (-pair[1].logit, pair[0].ranking.fusion_rank, pair[0].source.chunk_id),
        )
        pool = [
            replace(
                item,
                ranking=replace(
                    item.ranking,
                    reranker_rank=rank,
                    reranker_score=score.logit,
                    reranker_input_tokens=score.input_tokens,
                    reranker_window_count=score.windows,
                    full_passage_evaluated=True,
                ),
            )
            for rank, (item, score) in enumerate(reordered, 1)
        ]
        metrics |= {
            "reranked_candidate_count": len(pool),
            "reranker_pair_count": scores.pair_count,
            "reranker_model_load_ms": scores.model_load_ms,
            "reranker_inference_ms": scores.inference_ms,
        }
    final = []
    candidates = []
    for rank, item in enumerate(pool, 1):
        if rank <= config.top_k:
            source = replace(item.source, rank=rank)
            final.append(source)
            item = Candidate(source, replace(item.ranking, final_rank=rank))
        candidates.append(item)
    included = {item.source.chunk_id for item in pool}
    candidates.extend(item for item in ranked.candidates if item.source.chunk_id not in included)
    metrics |= {
        "candidate_count": len(final),
        "actual_strategy": (
            config.retrieval_strategy
            if config.retrieval_strategy != "hybrid_reranked" or scores is not None
            else None
        ),
    }
    return RetrievalResult(final, candidates, metrics)
