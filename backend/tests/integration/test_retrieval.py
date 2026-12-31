import json
import os
from math import hypot
from uuid import UUID, uuid4

import pymupdf
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from test_documents import FakeStorage, add_member, api_client, request, workspace
from test_embeddings import FakeProvider

from app.embedding.assets import model_directory
from app.embedding.provider import LocalBGEEmbeddingProvider
from app.models.chunks import ChunkSet
from app.models.embeddings import EmbeddingSet
from app.models.ingestion import IngestionJob
from app.models.research import Candidate
from app.services.chunking.runner import run as chunk
from app.services.embeddings.runner import run as embed
from app.services.ingestion.runner import run_job
from app.services.research.generation import Answer, Generation
from app.services.research.retrieval import (
    SearchRequest,
    configure,
    index_plan,
    order_query,
    retrieve,
)

pytestmark = pytest.mark.integration


def pdf(path, text):
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_textbox(pymupdf.Rect(50, 55, 510, 600), text, fontsize=11)
        document.save(path)
    return path.read_bytes()


def index_document(api, settings, database, root, source, engine, name, subject="owner"):
    response = request(
        api, "POST", root + "/documents", subject, files={"file": (name, source, "application/pdf")}
    )
    assert response.status_code == 201, response.text
    identity = UUID(response.json()["id"])
    with Session(database[1], expire_on_commit=False) as db:
        job = db.scalar(select(IngestionJob.id).where(IngestionJob.document_id == identity))
        db.rollback()
        assert run_job(db, api.app.state.storage, settings, job, "test") == "parsed"
        with db.begin():
            tasks = db.scalars(select(ChunkSet.id).where(ChunkSet.document_id == identity)).all()
        for task in tasks:
            assert chunk(db, settings, task) == "completed"
        with db.begin():
            embeddings = db.scalars(
                select(EmbeddingSet.id).where(EmbeddingSet.document_id == identity)
            ).all()
        assert len(embeddings) == 2
        for task in embeddings:
            assert embed(db, settings, task, engine) == "completed"
    return identity


class Encoder:
    def __init__(self, engine):
        self.engine = engine

    async def embed(self, _question):
        vector = self.engine.embed_documents(["The research measured evaporation rates."])[0].vector
        return vector, {"query_embedding_ms": 1.0}


class Controlled:
    def __init__(self, evidence="E1"):
        self.evidence = evidence
        self.requests = []

    def profile(self):
        return {"model": "controlled-provider"}

    async def generate(self, context):
        self.requests.append(json.loads(context.payload))
        return Generation(
            Answer(
                status="answered",
                answer=f"The study measured drying rates [{self.evidence}].",
                evidence_ids=[self.evidence],
                limitations=[],
            ),
            {"input_tokens": 42, "output_tokens": 12, "generation_ms": 2.0},
            self.profile(),
        )


def make_conversation(api, root, subject="owner"):
    result = request(api, "POST", root + "/conversations", subject, json={})
    assert result.status_code == 201
    return root + "/conversations/" + result.json()["id"]


def request_body(**values):
    return {
        "question": "What does the study say about evaporation?",
        "request_id": str(uuid4()),
    } | values


def events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return {
        name.removeprefix("event: "): json.loads(data.removeprefix("data: "))
        for part in response.text.strip().split("\n\n")
        if part.startswith("event: ")
        for name, data in [part.split("\n", 1)]
    }


@pytest.mark.parametrize("real", [False, pytest.param(True, marks=pytest.mark.real_embedding)])
def test_pdf_to_research_and_historical_invalidation(real, settings, database, tmp_path):
    if real and not os.getenv("VERITY_REAL_EMBEDDING"):
        pytest.skip("Set VERITY_REAL_EMBEDDING=1 with a pinned model cache.")
    settings = settings.model_copy(update={"embedding_enabled": True})
    model = (LocalBGEEmbeddingProvider if real else FakeProvider)(model_directory())
    with api_client(settings, database) as api:
        api.app.state.storage = FakeStorage()
        if not real:
            api.app.state.query_encoder = Encoder(model)
        provider = Controlled()
        api.app.state.llm = provider
        root = workspace(api)
        other = workspace(api, "other")
        first = index_document(
            api,
            settings,
            database,
            root,
            pdf(
                tmp_path / "water.pdf",
                "The research measured evaporation rates. The sample dried in 18 minutes.",
            ),
            model,
            "Water.pdf",
        )
        index_document(
            api,
            settings,
            database,
            other,
            pdf(tmp_path / "jazz.pdf", "A jazz quartet rehearsed for a theatre performance."),
            model,
            "Jazz.pdf",
            "other",
        )
        thread = make_conversation(api, root)
        body = request_body(scope="selected_documents", document_ids=[str(first)])
        results = events(request(api, "POST", thread + "/messages", json=body))
        assert list(results) == [
            "request_started",
            "retrieval_started",
            "retrieval_completed",
            "context_prepared",
            "generation_started",
            "response_completed",
        ], results
        answer = results["response_completed"]
        assert answer["answer"]["citations"][0]["document_name"] == "Water.pdf"
        run_id = answer["run_id"]
        trace = request(api, "GET", root + "/retrieval-runs/" + run_id).json()
        assert trace["metrics"]["actual_mode"] == "exact" and trace["candidates"][0]["cited"]
        assert trace["metrics"]["input_tokens"] == 42
        assert "text" not in trace["candidates"][0]
        assert request(api, "GET", thread).json()["title"] == body["question"]
        assert (
            request(api, "PATCH", thread, json={"title": "Water report"}).json()["title"]
            == "Water report"
        )
        replay = events(request(api, "POST", thread + "/messages", json=body))
        assert replay["request_replayed"]["run_id"] == run_id and len(provider.requests) == 1
        add_member(database, root, "reader", "viewer")
        assert request(api, "GET", thread, "reader").status_code == 404
        assert request(api, "GET", root + "/retrieval-runs/" + run_id, "reader").status_code == 404
        assert request(api, "GET", root + "/conversations", "reader").json()["items"] == []
        assert request(
            api,
            "POST",
            root + "/search",
            "reader",
            json={
                "question": body["question"],
                "mode": "approximate",
                "strategy": "structure",
            },
        ).json()["chunks"][0]["document_id"] == str(first)
        assert request(api, "POST", root + "/leave", "reader").status_code == 204
        assert (
            request(
                api,
                "POST",
                root + "/search",
                "reader",
                json={
                    "question": body["question"],
                },
            ).status_code
            == 404
        )
        foreign = request(
            api,
            "POST",
            other + "/search",
            "other",
            json={
                "question": body["question"],
                "scope": "selected_documents",
                "document_ids": [str(first)],
            },
        )
        assert foreign.status_code == 404
        bad = Controlled("E99")
        api.app.state.llm = bad
        result = events(request(api, "POST", thread + "/messages", json=request_body()))
        assert result["request_failed"]["code"] == "invalid_citations"
        api.app.state.llm = Controlled()
        with Session(database[1]) as db, db.begin():
            config = configure(settings, SearchRequest(question="question", mode="exact"))
            vector = model.embed_documents(["The research measured evaporation rates."])[0].vector
            assert hypot(*vector) == pytest.approx(1)
            assert not index_plan(
                db, order_query(UUID(root.split("/")[-1]), config, [], approximate=False), vector
            )
            exact, _stats = retrieve(db, UUID(root.split("/")[-1]), config, [], vector)
            approx, approximate_stats = retrieve(
                db,
                UUID(root.split("/")[-1]),
                config.model_copy(update={"mode": "approximate"}),
                [],
                vector,
            )
            assert exact[0].chunk_id == approx[0].chunk_id
            assert approximate_stats["actual_mode"] == "approximate", approximate_stats
            with db.begin_nested() as without_index:
                db.execute(text("DROP INDEX ix_chunk_embedding_cosine"))
                fallback, fallback_stats = retrieve(
                    db,
                    UUID(root.split("/")[-1]),
                    config.model_copy(update={"mode": "approximate"}),
                    [first],
                    vector,
                )
                assert [item.chunk_id for item in fallback] == [item.chunk_id for item in exact]
                assert fallback_stats["actual_mode"] == "exact"
                assert fallback_stats["fallback_reason"] == "planner"
                without_index.rollback()
        assert request(api, "DELETE", root + f"/documents/{first}").status_code == 204
        assert (
            request(
                api,
                "POST",
                root + "/search",
                json={
                    "question": body["question"],
                },
            ).json()["chunks"]
            == []
        )
        turns = request(api, "GET", thread + "/messages").json()["items"]
        assert turns[0]["status"] == "invalidated" and turns[0]["answer"] is None
        assert request(api, "GET", root + "/retrieval-runs/" + run_id).json()["candidates"] == []
        with Session(database[1]) as db:
            assert db.scalar(select(Candidate).where(Candidate.run_id == UUID(run_id))) is None
        assert request(api, "DELETE", thread).status_code == 204
        assert request(api, "GET", thread).status_code == 404


def test_empty_corpus_skips_generation(settings, database):
    with api_client(settings, database) as api:
        provider = Controlled()
        api.app.state.llm = provider
        root = workspace(api)
        conversation = make_conversation(api, root)
        answer = events(request(api, "POST", conversation + "/messages", json=request_body()))
        assert answer["response_completed"]["answer"]["status"] == "insufficient_evidence"
        assert not provider.requests


@pytest.mark.real_embedding
def test_retrieval_benchmark(settings, database, tmp_path):
    if not os.getenv("VERITY_REAL_EMBEDDING"):
        pytest.skip("Set VERITY_REAL_EMBEDDING=1 with a pinned model cache.")
    import runpy
    from pathlib import Path

    script = Path(__file__).resolve().parents[3] / "evaluation/retrieval_benchmark.py"
    fixture = runpy.run_path(str(script))
    fixture["write_corpus"](tmp_path)
    selected = settings.model_copy(update={"embedding_enabled": True})
    model = LocalBGEEmbeddingProvider(model_directory())
    with api_client(selected, database) as api:
        api.app.state.storage = FakeStorage()
        workspace_path = workspace(api)
        ids = {
            name: index_document(
                api,
                selected,
                database,
                workspace_path,
                (tmp_path / f"{name}.pdf").read_bytes(),
                model,
                f"{name}.pdf",
            )
            for name in fixture["SOURCES"]
        }
        with Session(database[1]) as db:
            report = fixture["benchmark"](db, selected, UUID(workspace_path.rsplit("/", 1)[1]), ids)
        assert report["answerable"] == 28 and report["unanswerable"] == 4
        assert len(report["experiments"]) == 4
        if target := os.getenv("VERITY_RETRIEVAL_REPORT"):
            Path(target).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("Retrieval benchmark", json.dumps(report, sort_keys=True))


def test_disconnect_and_concurrent_question_leave_terminal_state(settings, database, tmp_path):
    from app.api.research import events as frames
    from app.models.research import RetrievalRun
    from app.models.workspaces import User
    from app.services.research.history import start
    from app.services.research.retrieval import QuestionRequest

    with api_client(settings, database) as api:
        selected = settings.model_copy(update={"embedding_enabled": True})
        api.app.state.settings = selected
        api.app.state.storage = FakeStorage()
        model = FakeProvider(model_directory())
        api.app.state.query_encoder = Encoder(model)
        root = workspace(api)
        scope = UUID(root.rsplit("/", 1)[1])
        index_document(
            api,
            selected,
            database,
            root,
            pdf(tmp_path / "fixture.pdf", "The research measured evaporation rates."),
            model,
            "Measure.pdf",
        )
        thread = make_conversation(api, root)
        thread_id = UUID(thread.rsplit("/", 1)[1])
        body = QuestionRequest(**request_body())
        config = configure(selected, body)
        with Session(database[1], expire_on_commit=False) as db:
            user = db.scalar(select(User).where(User.clerk_user_id == "user_owner"))
            db.commit()
            run, fresh = start(db, scope, user, thread_id, body, config, 120)
            assert fresh
        duplicate = events(
            request(api, "POST", thread + "/messages", json=body.model_dump(mode="json"))
        )
        assert duplicate["request_replayed"]["status"] == "pending"
        assert request(api, "POST", thread + "/messages", json=request_body()).status_code == 409

        class Waiting(Controlled):
            async def generate(self, context):
                import asyncio

                await asyncio.sleep(100)
                return await super().generate(context)

        api.app.state.llm = Waiting()

        async def disconnect():
            stream = frames(api.app, scope, user, thread_id, run, body, config)
            try:
                async for frame in stream:
                    if frame.startswith("event: generation_started"):
                        return
            finally:
                await stream.aclose()

        api.portal.call(disconnect)
        with Session(database[1]) as db:
            assert db.get(RetrievalRun, run).status == "cancelled"
        displayed = request(api, "GET", thread + "/messages").json()["items"][0]
        assert displayed["answer"] is None and displayed["failure_code"] == "request_cancelled"
