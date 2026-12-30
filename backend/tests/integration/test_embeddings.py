import json
import os
import runpy
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import hypot
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from celery.contrib.testing.worker import start_worker
from kombu.exceptions import OperationalError
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session
from test_documents import FakeStorage, add_member, api_client, request, upload, workspace
from test_pdf_ingestion import fixture_pdf

from app.embedding.assets import model_directory
from app.embedding.profile import BGE
from app.embedding.provider import EmbeddingResult, LocalBGEEmbeddingProvider, unit_vector
from app.models.chunks import ChunkSet, DocumentChunk
from app.models.documents import Document
from app.models.embeddings import ChunkEmbedding, EmbeddingSet
from app.models.ingestion import IngestionJob, ParsedDocument
from app.services.chunking.runner import run as chunk
from app.services.embeddings.admin import backfill
from app.services.embeddings.benchmark import compare
from app.services.embeddings.jobs import claim_set, recover
from app.services.embeddings.runner import cache_lookup, generate_attempt, run
from app.services.ingestion.dispatch import dispatch, dispatch_chunks, dispatch_embeddings
from app.services.ingestion.runner import run_job
from app.services.storage import S3Storage
from app.workers.celery_app import create_celery_app

pytestmark = pytest.mark.integration


class FakeProvider(LocalBGEEmbeddingProvider):
    def embed_documents(self, texts):
        return [
            EmbeddingResult(
                unit_vector([value + 1 for value in sha256(text.encode()).digest()] * 12),
                self.count_input_tokens(text),
            )
            for text in texts
        ]


def wait_for_sets(api, uri, done):
    for _ in range(150):
        response = request(api, "GET", uri + "/indexing")
        assert response.status_code == 200, response.text
        data = response.json()
        if done(data):
            return data
        time.sleep(0.1)
    pytest.fail(f"Indexing did not settle: {data}")


@pytest.mark.parametrize("real", [False, pytest.param(True, marks=pytest.mark.real_embedding)])
def test_pdf_to_indexed_with_actual_worker(real, settings, database, tmp_path, monkeypatch):
    broker, endpoint = os.getenv("VERITY_TEST_REDIS_URL"), os.getenv("VERITY_TEST_S3_ENDPOINT")
    if not broker or not endpoint:
        pytest.skip("Set the isolated Redis and MinIO fixture environment.")
    if real and not os.getenv("VERITY_REAL_EMBEDDING"):
        pytest.skip("Set VERITY_REAL_EMBEDDING=1 after installing the pinned model.")
    access = os.environ["VERITY_TEST_S3_ACCESS_KEY"]
    secret = os.environ["VERITY_TEST_S3_SECRET_KEY"]
    bucket = f"verity-embedding-{uuid4().hex}"
    settings = settings.model_copy(
        update={
            "embedding_enabled": True,
            "s3_endpoint_url": endpoint,
            "s3_bucket": bucket,
            "s3_access_key_id": SecretStr(access),
            "s3_secret_access_key": SecretStr(secret),
            "celery_broker_url": broker,
            "celery_result_backend": None,
        }
    )
    for variable, value in {
        "APP_ENV": "test",
        "DATABASE_URL": database[0],
        "S3_ENDPOINT_URL": endpoint,
        "S3_BUCKET": bucket,
        "S3_ACCESS_KEY_ID": access,
        "S3_SECRET_ACCESS_KEY": secret,
        "CELERY_BROKER_URL": broker,
        "EMBEDDING_ENABLED": "true",
        "DOCUMENT_PARSER_PROVIDER": "pymupdf",
    }.items():
        monkeypatch.setenv(variable, value)
    if not real:
        monkeypatch.setattr("app.services.embeddings.runner.provider", FakeProvider)
    celery = create_celery_app(settings)
    storage = S3Storage(settings)
    storage.ensure_bucket()
    try:
        with (
            api_client(settings, database) as api,
            start_worker(
                celery,
                perform_ping_check=False,
                pool="prefork",
                concurrency=1,
                queues=["celery", "embeddings"],
                shutdown_timeout=20,
            ),
        ):
            path = workspace(api)
            original = fixture_pdf(tmp_path / "research.pdf")
            response = upload(api, path, data=original.read_bytes())
            assert response.status_code == 201, response.text
            doc_id = UUID(response.json()["id"])
            uri = f"{path}/documents/{doc_id}"
            with Session(database[1], expire_on_commit=False) as db:
                assert dispatch(db, celery, settings, 10) == 1
                wait_for_sets(api, uri, lambda value: value["parsed_document_id"])
                assert dispatch_chunks(db, celery, settings, 10) == 4
                wait_for_sets(
                    api,
                    uri,
                    lambda value: all(row["status"] == "pending" for row in value["strategies"]),
                )
                assert dispatch_embeddings(db, celery, settings, 10) == 2
            data = wait_for_sets(
                api,
                uri,
                lambda value: (
                    value["indexed"]
                    or any(row["status"] == "failed" for row in value["strategies"])
                ),
            )
            assert data["indexed"], data
            assert len(data["strategies"]) == 2
            assert sum(row["cache_hit_count"] for row in data["strategies"]) == 1
            assert sum(row["computed_count"] for row in data["strategies"]) == 1
            assert all(row["dimensions"] == 384 for row in data["strategies"])
            assert "embedding" not in data["strategies"][0]
            other = workspace(api, "other")
            assert (
                request(api, "GET", f"{other}/documents/{doc_id}/indexing", "other").status_code
                == 404
            )
            add_member(database, path, "viewer", "viewer")
            assert request(api, "POST", uri + "/indexing/reprocess", "viewer").status_code == 403
            page = request(api, "GET", uri + "/embedding-sets?page_size=1", "viewer")
            assert page.status_code == 200 and page.json()["has_next"]
            with Session(database[1]) as db:
                document = db.get(Document, doc_id)
                key = document.storage_key
                rows = db.execute(
                    select(ChunkEmbedding, DocumentChunk).join(
                        DocumentChunk, DocumentChunk.id == ChunkEmbedding.chunk_id
                    )
                ).all()
                assert len(rows) == 2
                for vector, source in rows:
                    assert len(vector.embedding) == 384
                    assert hypot(*vector.embedding) == pytest.approx(1.0, abs=1e-6)
                    assert vector.input_token_count == source.token_count <= 512
                    assert source.source_segments and vector.input_hash == source.content_hash
                    assert vector.workspace_id == document.workspace_id
                assert db.scalar(select(func.vector_dims(ChunkEmbedding.embedding)).limit(1)) == 384
                index = db.scalar(
                    text(
                        "SELECT indexdef FROM pg_indexes "
                        "WHERE indexname = 'ix_chunk_embedding_cosine'"
                    )
                )
                assert "hnsw" in index and "vector_cosine_ops" in index
                assert "ef_construction" in index and "m='16'" in index
                ids = [row[0].embedding_set_id for row in rows]
                other_scope = UUID(other.split("/")[-1])
                digest = rows[0][0].input_hash
            with Session(database[1]) as db:
                assert cache_lookup(db, other_scope, BGE.id, {digest}) == {}
                assert cache_lookup(db, document.workspace_id, uuid4(), {digest}) == {}
            with Session(database[1]) as db, pytest.raises(DataError), db.begin():
                db.execute(text("UPDATE chunk_embeddings SET embedding = '[1]'::vector"))
            if real:
                engine = LocalBGEEmbeddingProvider(model_directory())
                triplet = [
                    "A controlled experiment measured the evaporation of water.",
                    "The researchers recorded the rate of water evaporation.",
                    "A jazz band rehearsed for its concert.",
                ]
                sample = engine.embed_documents(triplet)
                query = engine.embed_query(triplet[0])
                assert query.input_token_count > sample[0].input_token_count
                assert len(query.vector) == 384
                cosine = [
                    sum(x * y for x, y in zip(sample[0].vector, item.vector, strict=True))
                    for item in sample[1:]
                ]
                assert cosine[0] > cosine[1] + 0.05
                report_pdf = tmp_path / "benchmark.pdf"
                fixture = Path(__file__).resolve().parents[3] / "evaluation/chunking_fixture.py"
                runpy.run_path(str(fixture))["write_fixture"](report_pdf)
                uploaded = upload(api, path, data=report_pdf.read_bytes())
                assert uploaded.status_code == 201
                report_id = UUID(uploaded.json()["id"])
                report_uri = f"{path}/documents/{report_id}"
                with Session(database[1], expire_on_commit=False) as db:
                    assert dispatch(db, celery, settings, 10) == 1
                    wait_for_sets(api, report_uri, lambda value: value["parsed_document_id"])
                    assert dispatch_chunks(db, celery, settings, 10) == 4
                    wait_for_sets(
                        api,
                        report_uri,
                        lambda value: all(
                            row["chunk_status"] == "completed" for row in value["strategies"]
                        ),
                    )
                    benchmark = compare(db, settings, document.workspace_id, report_id, [1, 8])
                    assert benchmark and all(
                        item["cache_hits"] == item["chunk_count"] > 1
                        for strategy in benchmark["strategies"].values()
                        for item in strategy["runs"]
                        if item["cache"] == "warm"
                    )
                    if report_path := os.getenv("VERITY_EMBEDDING_REPORT"):
                        Path(report_path).write_text(
                            json.dumps(benchmark, indent=2), encoding="utf-8"
                        )
                assert request(api, "DELETE", report_uri).status_code == 204
                print("BGE cosine sanity check", [round(x, 4) for x in cosine])
                print(
                    "Persisted indexing measurements",
                    {row["strategy"]: row["metrics"] for row in data["strategies"]},
                )
            assert request(api, "DELETE", uri).status_code == 204
            assert storage.stat(key) is None
            with Session(database[1], expire_on_commit=False) as db:
                assert run(db, settings, ids[0]) == "skipped"
                with db.begin():
                    for table in (EmbeddingSet, ChunkEmbedding, DocumentChunk, ParsedDocument):
                        assert db.scalar(select(func.count()).select_from(table)) == 0
            with Session(database[1]) as db:
                assert cache_lookup(db, document.workspace_id, BGE.id, {digest}) == {}
    finally:
        for item in storage.client.list_objects_v2(Bucket=bucket).get("Contents", []):
            storage.delete(item["Key"])
        storage.client.delete_bucket(Bucket=bucket)
        storage.close()
        celery.close()


def test_backfill_failure_lease_retry_and_stale_publication(settings, database, tmp_path):
    engine = database[1]
    indexing_settings = settings.model_copy(update={"embedding_enabled": True})
    fake = FakeProvider(model_directory())
    with api_client(settings, database) as api:
        storage = FakeStorage()
        api.app.state.storage = storage
        path = workspace(api)
        pdf = fixture_pdf(tmp_path / "leases.pdf")
        result = upload(api, path, data=pdf.read_bytes())
        assert result.status_code == 201
        uri = f"{path}/documents/{result.json()['id']}"
        with Session(engine, expire_on_commit=False) as db:
            job = db.scalar(select(IngestionJob.id))
            db.rollback()
            assert run_job(db, storage, settings, job, "parse") == "parsed"
            assert backfill(db, indexing_settings, 1) == (2, 0)
            assert backfill(db, indexing_settings, 1) == (0, 0)
            with db.begin():
                chunk_id = db.scalar(
                    select(ChunkSet.id).where(
                        ChunkSet.configuration["tokenizer_name"].as_string() == BGE.tokenizer,
                        ChunkSet.strategy == "fixed",
                    )
                )
            assert chunk(db, indexing_settings, chunk_id) == "completed"
            with db.begin():
                set_id = db.scalar(select(EmbeddingSet.id))

            class Offline:
                def send_task(self, task, *, args, task_id, retry):
                    assert task == "verity.embed_chunks" and args == [str(set_id)]
                    raise OperationalError("broker offline")

            assert dispatch_embeddings(db, Offline(), indexing_settings, 10) == 0
            with db.begin():
                assert db.get(EmbeddingSet, set_id).status == "pending"
                db.get(EmbeddingSet, set_id).max_attempts = 1

        def claim(_):
            with Session(engine) as db:
                return claim_set(db, indexing_settings, set_id)

        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = [one for one in pool.map(claim, range(2)) if one]
        assert len(claims) == 1
        stale = claims[0]
        assert request(api, "DELETE", uri).json()["error"]["code"] == "embedding_running"
        with Session(engine, expire_on_commit=False) as db:
            with db.begin():
                db.get(EmbeddingSet, set_id).lease_expires_at = datetime.now(UTC) - timedelta(
                    seconds=1
                )
            assert recover(db, indexing_settings, 10) == 1
            assert recover(db, indexing_settings, 10) == 0
            assert generate_attempt(db, indexing_settings, stale, fake) == "superseded"
            with db.begin():
                assert db.get(EmbeddingSet, set_id).status == "failed"
                assert db.scalar(select(func.count()).select_from(ChunkEmbedding)) == 0
            assert backfill(db, indexing_settings, 1, retry=True) == (0, 1)

            class Incomplete(FakeProvider):
                def embed_documents(self, texts):
                    return []

            assert (
                run(db, indexing_settings, set_id, Incomplete(model_directory()))
                == "invalid_output"
            )
            with db.begin():
                assert db.scalar(select(func.count()).select_from(ChunkEmbedding)) == 0
            assert backfill(db, indexing_settings, 1, retry=True) == (0, 1)
            assert run(db, indexing_settings, set_id, fake) == "completed"
            assert run(db, indexing_settings, set_id, fake) == "skipped"
            with db.begin():
                row = db.scalars(select(ChunkEmbedding)).one()
                assert db.scalar(
                    select(row.__class__.embedding.cosine_distance(row.embedding))
                ) == pytest.approx(0.0)
            with pytest.raises(IntegrityError), db.begin():
                row.workspace_id = uuid4()
                db.flush()
            assert backfill(db, indexing_settings, 1, retry=True) == (0, 0)
        response = request(api, "POST", uri + "/reprocess")
        new_job = UUID(response.json()["latest_job"]["id"])
        with Session(engine, expire_on_commit=False) as db:
            assert run_job(db, storage, indexing_settings, new_job, "replace") == "parsed"
            assert generate_attempt(db, indexing_settings, stale, fake) == "superseded"
            with db.begin():
                assert db.get(EmbeddingSet, set_id) is None
                assert db.scalar(select(func.count()).select_from(ChunkEmbedding)) == 0
