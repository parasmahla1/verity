from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from test_documents import FakeStorage, api_client, request, workspace
from test_embeddings import FakeProvider
from test_retrieval import (
    Controlled,
    Encoder,
    events,
    index_document,
    make_conversation,
    pdf,
    request_body,
)

from app.core.exceptions import ApplicationError
from app.embedding.assets import model_directory
from app.models.ingestion import IngestionJob
from app.reranking.model import Score, ScoredBatch
from app.services.ingestion.runner import run_job
from app.services.research.hybrid import lexical_query


class ControlledReranker:
    async def rerank(self, question, passages):
        assert all("private-orchid" not in passage for passage in passages)
        return ScoredBatch([Score(float(rank), 30, 1) for rank, _ in enumerate(passages)], 0, 1)


@pytest.mark.integration
def test_lexical_query_and_index(database):
    with Session(database[1]) as db, db.begin():
        assert lexical_query(db, "the and of", 32) is None
        full_width = "\uff57\uff41\uff54\uff45\uff52"
        hostile = lexical_query(db, f"""RG-A17 21.5 OR !secret <-> "AND" {full_width}""", 32)
        assert hostile == lexical_query(db, """RG-A17 21.5 OR !secret <-> "AND" water""", 32)
        assert " | " in hostile and "'21.5'" in hostile and "'water'" in hostile
        assert "'secret'" in hostile and "'rg-a17'" in hostile
        assert "!" not in hostile and "<->" not in hostile
        assert (
            len(lexical_query(db, " ".join(f"term{n}" for n in range(60)), 32).split(" | ")) == 32
        )
        db.execute(text("SET LOCAL enable_seqscan = off"))
        plan = db.execute(
            text(
                "EXPLAIN (FORMAT JSON) SELECT id FROM document_chunks "
                "WHERE search_vector @@ plainto_tsquery('english', 'water')"
            )
        ).scalar_one()
        assert "ix_document_chunks_search_vector" in str(plan)


@pytest.mark.integration
def test_pdf_to_hybrid_citations_and_history(settings, database, tmp_path: Path):
    settings = settings.model_copy(update={"embedding_enabled": True})
    with api_client(settings, database) as api:
        api.app.state.storage = FakeStorage()
        model = FakeProvider(model_directory())
        encoder = Encoder(model)
        api.app.state.query_encoder = encoder
        api.app.state.reranker = ControlledReranker()
        provider = Controlled()
        api.app.state.llm = provider
        primary = workspace(api)
        other = workspace(api, "other")
        documents = [
            index_document(
                api, settings, database, scope, pdf(tmp_path / name, passage), model, name, user
            )
            for scope, name, passage, user in (
                (primary, "One.pdf", "The RG-A17 evaporation test was 21.5 minutes.", "owner"),
                (
                    primary,
                    "Two.pdf",
                    "A separate RG-A17 evaporation trial recorded 11.0 minutes.",
                    "owner",
                ),
                (other, "Private.pdf", "RG-A17 evaporation measurement private-orchid.", "other"),
            )
        ]
        one, two = map(str, documents[:2])

        class NoEmbedding:
            async def embed(self, question):
                raise AssertionError("Keyword retrieval used the embedding model.")

        api.app.state.query_encoder = NoEmbedding()
        uri = primary + "/search"
        query = {"question": "RG-A17 evaporation", "retrieval_strategy": "lexical"}
        results = request(api, "POST", uri, json=query)
        assert results.status_code == 200, results.text
        hits = results.json()["chunks"]
        assert {item["document_id"] for item in hits} == {one, two}
        assert all(item["cosine_similarity"] is None and item["lexical_score"] > 0 for item in hits)
        empty = request(api, "POST", uri, json=query | {"question": "and the"}).json()
        assert empty["chunks"] == [] and empty["metrics"]["lexical_query_empty"]
        limited = request(api, "POST", uri, json=query | {"top_k": 1}).json()["chunks"]
        assert [item["chunk_id"] for item in limited] == [hits[0]["chunk_id"]]
        api.app.state.query_encoder = encoder
        hybrid = query | {"retrieval_strategy": "hybrid"}
        ranked = request(api, "POST", uri, json=hybrid).json()["chunks"]
        assert all(item["semantic_rank"] and item["lexical_rank"] for item in ranked)
        assert [item["fusion_rank"] for item in ranked] == [1, 2]
        scoped = {"scope": "selected_documents", "document_ids": [one]}
        assert [
            item["document_id"]
            for item in request(api, "POST", uri, json=hybrid | scoped).json()["chunks"]
        ] == [one]
        assert (
            request(
                api, "POST", uri, json=hybrid | scoped | {"document_ids": [str(documents[2])]}
            ).status_code
            == 404
        )

        thread = make_conversation(api, primary)
        question = request_body(**(query | {"retrieval_strategy": "hybrid_reranked", "top_k": 1}))
        frames = events(request(api, "POST", thread + "/messages", json=question))
        assert list(frames) == [
            "request_started",
            "retrieval_started",
            "semantic_retrieval_completed",
            "lexical_retrieval_completed",
            "rank_fusion_completed",
            "reranking_started",
            "reranking_completed",
            "retrieval_completed",
            "context_prepared",
            "generation_started",
            "response_completed",
        ], frames
        answer = frames["response_completed"]
        assert len(provider.requests[0]["evidence"]) == 1
        trace_url = primary + "/retrieval-runs/" + answer["run_id"]
        trace = request(api, "GET", trace_url).json()
        assert trace["metrics"]["actual_strategy"] == "hybrid_reranked"
        assert trace["metrics"]["candidate_overlap"] == 2
        assert (
            trace["configuration"]["pipeline"]["reranker_revision"] == trace["reranker"]["revision"]
        )
        assert trace["candidates"][0]["fusion_rank"] == 2
        assert trace["candidates"][0]["final_rank"] == 1
        assert trace["candidates"][0]["reranker_score"] == 1
        assert trace["candidates"][1]["exclusion_reason"] == "outside_final_top_k"
        assert answer["answer"]["citations"][0]["chunk_id"] == trace["candidates"][0]["chunk_id"]
        assert request(api, "GET", trace_url, "other").status_code == 404

        class Missing:
            async def rerank(self, question, passages):
                raise ApplicationError(503, "reranker_unavailable", "Unavailable.")

        api.app.state.reranker = Missing()
        failure = events(request(api, "POST", thread + "/messages", json=question | request_body()))
        assert failure["request_failed"]["code"] == "reranker_unavailable"
        failed_trace = request(
            api, "GET", primary + "/retrieval-runs/" + failure["request_failed"]["run_id"]
        ).json()
        assert failed_trace["metrics"]["failure_component"] == "reranker"
        assert failed_trace["metrics"]["actual_strategy"] is None
        assert len(provider.requests) == 1

        assert request(api, "DELETE", primary + "/documents/" + one).status_code == 204
        assert request(api, "GET", trace_url).json()["status"] == "invalidated"
        assert {
            item["document_id"] for item in request(api, "POST", uri, json=query).json()["chunks"]
        } == {two}
        assert request(api, "POST", primary + f"/documents/{two}/reprocess").status_code == 202
        with Session(database[1], expire_on_commit=False) as db:
            latest = db.scalar(
                select(IngestionJob.id)
                .where(IngestionJob.document_id == UUID(two))
                .order_by(IngestionJob.created_at.desc())
            )
            db.rollback()
            assert run_job(db, api.app.state.storage, settings, latest, "test") == "parsed"
        assert request(api, "POST", uri, json=query).json()["chunks"] == []


@pytest.mark.integration
@pytest.mark.real_reranker
def test_real_hybrid_benchmark(settings, database, tmp_path, monkeypatch):
    import json
    import os

    if not os.getenv("VERITY_REAL_RERANKER"):
        pytest.skip("Set VERITY_REAL_RERANKER=1 and install pinned reranker and embedding assets.")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "evaluation"))
    from hybrid_benchmark import CORPUS, benchmark, markdown, write_corpus

    from app.embedding.provider import LocalBGEEmbeddingProvider

    write_corpus(tmp_path)
    settings = settings.model_copy(
        update={
            "embedding_enabled": True,
            "embedding_cpu_threads": int(os.getenv("VERITY_BENCHMARK_THREADS", "2")),
        }
    )
    model = LocalBGEEmbeddingProvider(model_directory(), settings.embedding_cpu_threads)
    with api_client(settings, database) as api:
        api.app.state.storage = FakeStorage()
        root = workspace(api)
        docs = {
            label: index_document(
                api,
                settings,
                database,
                root,
                (tmp_path / f"{label}.pdf").read_bytes(),
                model,
                f"{label}.pdf",
            )
            for label in CORPUS
        }
    with Session(database[1]) as db:
        report = benchmark(
            db, settings, UUID(root.rsplit("/", 1)[1]), docs, lambda msg: print(msg, flush=True)
        )
    assert report["splits"]["heldout"]["E3"]["failed_or_empty_reranker"] == 0
    assert report["splits"]["dev"]["E3"]["reranker_cold_load_ms"] > 0
    assert report["splits"]["heldout"]["E3"]["counts"]["reranker_pair_count"]["mean"] > 0
    if target := os.getenv("VERITY_HYBRID_REPORT"):
        Path(target).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        Path(target).with_suffix(".md").write_text(markdown(report), encoding="utf-8")
    print(markdown(report))
