import json
import os
import runpy
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
import pytest
from celery.contrib.testing.worker import start_worker
from kombu.exceptions import OperationalError
from pydantic import SecretStr
from sqlalchemy import event, func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from test_documents import FakeStorage, add_member, api_client, request, upload, workspace
from test_pdf_ingestion import fixture_pdf

from app.chunking.engine import count
from app.models.chunks import ChunkSet, ChunkStatus, DocumentChunk
from app.models.documents import Document, IngestionStatus
from app.models.ingestion import IngestionJob, JobStatus, ParsedDocument, ParsedElement, ParsedPage
from app.services.chunking.inspect import compare
from app.services.chunking.jobs import claim_set, recover
from app.services.chunking.runner import generate_attempt, run
from app.services.ingestion.dispatch import (
    dispatch,
    dispatch_chunks,
    enqueue_existing_chunks,
    inconsistent,
)
from app.services.ingestion.jobs import claim_job, publish_result, record_failure, recover_expired
from app.services.ingestion.parser import IngestionError, PyMuPDFParser
from app.services.ingestion.runner import run_job
from app.services.storage import S3Storage
from app.workers.celery_app import create_celery_app

pytestmark = pytest.mark.integration


@pytest.fixture
def ingest(settings, database, tmp_path):
    with api_client(settings, database) as api:
        storage = FakeStorage()
        api.app.state.storage = storage
        path = workspace(api)
        pdf = fixture_pdf(tmp_path / "source.pdf")
        response = upload(api, path, data=pdf.read_bytes())
        assert response.status_code == 201, response.text
        assert response.json()["ingestion_status"] == "pending"
        uri = f"{path}/documents/{response.json()['id']}"
        with Session(database[1], expire_on_commit=False) as db:
            job = db.scalars(select(IngestionJob)).one()
        yield api, storage, uri, pdf, job


def test_delivery_failure_and_redrive(settings, database, ingest):
    _, _, _, _, job = ingest

    class Broker:
        def __init__(self):
            self.calls = []
            self.online = False

        def send_task(self, name, *, args, task_id, retry):
            assert name == "verity.ingest_document" and retry is False
            assert args == [str(job.id)]
            with Session(database[1]) as observer:
                assert observer.get(IngestionJob, job.id).celery_task_id == task_id
            if not self.online:
                raise OperationalError("broker unavailable")
            self.calls.append(task_id)

    broker = Broker()
    with Session(database[1], expire_on_commit=False) as db:
        assert dispatch(db, broker, settings, 10) == 0
        assert dispatch(db, broker, settings, 10) == 0
        with db.begin():
            state = db.get(IngestionJob, job.id)
            assert state.status == JobStatus.PENDING
            state.dispatch_after = datetime.now(UTC) - timedelta(seconds=1)
        broker.online = True
        assert dispatch(db, broker, settings, 10) == 1
        assert dispatch(db, broker, settings, 10) == 0 and len(broker.calls) == 1


def test_concurrent_claim_expiry_and_fencing(settings, database, ingest):
    api, storage, uri, pdf, job = ingest
    engine = database[1]

    def claim(task_id: str):
        with Session(engine, expire_on_commit=False) as db:
            return claim_job(db, settings, job.id, task_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        valid = [item for item in pool.map(claim, ("first", "second")) if item is not None]
    assert len(valid) == 1
    old = valid[0]
    assert request(api, "DELETE", uri).json()["error"]["code"] == "ingestion_running"
    result = PyMuPDFParser().parse(pdf, old.config)
    with Session(engine, expire_on_commit=False) as db:
        with db.begin():
            db.execute(
                update(IngestionJob).values(
                    lease_expires_at=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
        assert publish_result(db, settings, old, result) is False
        assert recover_expired(db, settings, 10) == 1
        assert recover_expired(db, settings, 10) == 0
        with db.begin():
            item = db.get(IngestionJob, job.id)
            assert item.status == JobStatus.RETRY_WAIT and item.attempt_count == 1
            item.available_at = datetime.now(UTC) - timedelta(seconds=1)
    current = claim("replacement")
    assert current is not None and current.token != old.token
    with Session(engine, expire_on_commit=False) as db:
        assert publish_result(db, settings, old, result) is False
        assert publish_result(db, settings, current, result) is True
        assert publish_result(db, settings, current, result) is False
        assert run_job(db, storage, settings, job.id, "duplicate") == "skipped"
        with db.begin():
            assert db.scalar(select(func.count()).select_from(ParsedDocument)) == 1
            assert db.scalar(select(func.count()).select_from(ParsedPage)) == 2
            assert db.scalar(select(func.count()).select_from(ParsedElement)) >= 3
    assert request(api, "GET", uri + "/ingestion").json()["latest_job"]["attempt_count"] == 2


def test_reprocessing_failure_preserves_active_representation(
    settings, database, ingest, monkeypatch
):
    api, storage, uri, _, job = ingest
    path = uri.split("/documents/")[0]
    add_member(database, path, "viewer", "viewer")
    add_member(database, path, "editor", "editor")
    other = workspace(api, "other")
    assert (
        request(
            api, "GET", other + "/documents/" + str(job.document_id) + "/ingestion", "other"
        ).status_code
        == 404
    )
    assert request(api, "POST", uri + "/reprocess", "viewer").status_code == 403
    assert request(api, "POST", uri + "/reprocess", "editor").status_code == 409
    with Session(database[1], expire_on_commit=False) as db:
        assert run_job(db, storage, settings, job.id, "first") == "parsed"
    initial = request(api, "GET", uri + "/ingestion", "viewer").json()
    assert initial["parsed"]["page_count"] == 2
    assert "source_text" not in str(initial)
    queued = request(api, "POST", uri + "/reprocess", "editor")
    assert queued.status_code == 202, queued.text
    replacement = UUID(queued.json()["latest_job"]["id"])

    def corrupt_result(_session, _context, _instances):
        if any(isinstance(value, ParsedDocument) for value in _session.new):
            raise SQLAlchemyError("private value must not be exposed")

    event.listen(Session, "before_flush", corrupt_result)
    try:
        with Session(database[1], expire_on_commit=False) as db:
            assert (
                run_job(db, storage, settings, replacement, "replacement") == "database_unavailable"
            )
    finally:
        event.remove(Session, "before_flush", corrupt_result)
    retry = request(api, "GET", uri + "/ingestion").json()
    assert retry["ingestion_status"] == "retry_wait"
    assert retry["parsed"] == initial["parsed"]
    assert "private value" not in str(retry)

    with Session(database[1], expire_on_commit=False) as db:
        with db.begin():
            db.execute(
                update(IngestionJob)
                .where(IngestionJob.id == replacement)
                .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert run_job(db, storage, settings, replacement, "retry") == "parsed"
    after = request(api, "GET", uri + "/ingestion").json()
    assert after["parsed"]["ingestion_job_id"] == str(replacement)
    assert after["ingestion_status"] == "parsed"


def test_retry_exhaustion_and_incompatible_storage(settings, database, ingest):
    api, storage, uri, _, job = ingest
    with Session(database[1], expire_on_commit=False) as db:
        with db.begin():
            active = db.get(IngestionJob, job.id)
            active.max_attempts = 2
        first = claim_job(db, settings, job.id, "first")
        assert first is not None
        assert record_failure(
            db, settings, first, IngestionError("storage_unavailable", retryable=True)
        )
        assert claim_job(db, settings, job.id, "too-early") is None
        with db.begin():
            active = db.get(IngestionJob, job.id)
            active.available_at = datetime.now(UTC) - timedelta(seconds=1)
        last = claim_job(db, settings, job.id, "last")
        assert last is not None
        assert record_failure(
            db, settings, last, IngestionError("storage_unavailable", retryable=True)
        )
    state = request(api, "GET", uri + "/ingestion").json()
    assert state["ingestion_status"] == "failed"
    assert state["latest_job"]["attempt_count"] == 2
    assert state["parsed"] is None and len(storage.objects) == 1
    queued = request(api, "POST", uri + "/reprocess").json()
    replacement = UUID(queued["latest_job"]["id"])
    with Session(database[1], expire_on_commit=False) as db, db.begin():
        document = db.get(Document, job.document_id)
        document.storage_status = "delete_failed"
    with Session(database[1], expire_on_commit=False) as db:
        assert claim_job(db, settings, replacement, "off-limits") is None
        assert inconsistent(db, 5) == [job.document_id]
    assert request(api, "POST", uri + "/reprocess").status_code == 409


@pytest.mark.parametrize("failure", ["invalid_pdf", "ocr_required"])
def test_unsupported_pdf_terminal_failure(settings, database, tmp_path, monkeypatch, failure):
    source = b"%PDF-1.4\ninvalid body"
    if failure == "ocr_required":
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            image = pymupdf.Pixmap(pymupdf.csRGB, 2, 2, bytes(12), False)
            page.insert_image(pymupdf.Rect(20, 20, 100, 100), pixmap=image)
            source = pdf.tobytes()
    with api_client(settings, database) as api:
        storage = FakeStorage()
        api.app.state.storage = storage
        path = workspace(api)
        response = upload(api, path, data=source)
        assert response.status_code == 201
        uri = f"{path}/documents/{response.json()['id']}"
        job_id = UUID(request(api, "GET", uri + "/ingestion").json()["latest_job"]["id"])
        monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
        with Session(database[1], expire_on_commit=False) as db:
            assert run_job(db, storage, settings, job_id, "unsupported") == failure
        state = request(api, "GET", uri + "/ingestion").json()
        assert state["ingestion_status"] == "failed"
        assert state["latest_job"]["failure_code"] == failure
        assert state["latest_job"]["attempt_count"] == 1 and state["parsed"] is None
        assert request(api, "GET", uri + "/download").content == source
        assert not list(tmp_path.glob("verity-parse-*"))


def test_actual_celery_minio_pipeline(settings, database, tmp_path, monkeypatch):
    endpoint = os.getenv("VERITY_TEST_S3_ENDPOINT")
    broker = os.getenv("VERITY_TEST_REDIS_URL")
    if not endpoint or not broker:
        pytest.skip(
            "Set VERITY_TEST_S3_ENDPOINT and VERITY_TEST_REDIS_URL for the full broker workflow"
        )
    access = os.environ["VERITY_TEST_S3_ACCESS_KEY"]
    secret = os.environ["VERITY_TEST_S3_SECRET_KEY"]
    bucket = f"verity-parse-{uuid4().hex}"
    settings = settings.model_copy(
        update={
            "s3_endpoint_url": endpoint,
            "s3_bucket": bucket,
            "s3_access_key_id": SecretStr(access),
            "s3_secret_access_key": SecretStr(secret),
            "celery_broker_url": broker,
            "celery_result_backend": None,
        }
    )
    for key, value in {
        "DATABASE_URL": database[0],
        "S3_ENDPOINT_URL": endpoint,
        "S3_BUCKET": bucket,
        "S3_ACCESS_KEY_ID": access,
        "S3_SECRET_ACCESS_KEY": secret,
        "CELERY_BROKER_URL": broker,
        "DOCUMENT_PARSER_PROVIDER": "pymupdf",
        "EMBEDDING_ENABLED": "false",
        "APP_ENV": "test",
    }.items():
        monkeypatch.setenv(key, value)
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
                shutdown_timeout=15,
            ),
        ):
            path = workspace(api)
            pdf = tmp_path / "real.pdf"
            fixture = Path(__file__).resolve().parents[3] / "evaluation/chunking_fixture.py"
            runpy.run_path(str(fixture))["write_fixture"](pdf)
            response = upload(api, path, data=pdf.read_bytes())
            assert response.status_code == 201, response.text
            uri = f"{path}/documents/{response.json()['id']}"
            with Session(database[1], expire_on_commit=False) as db:
                assert dispatch(db, celery, settings, 10) == 1
            for _ in range(100):
                state = request(api, "GET", uri + "/ingestion").json()
                if state["ingestion_status"] in {"parsed", "failed"}:
                    break
                time.sleep(0.1)
            assert state["ingestion_status"] == "parsed", state
            assert state["latest_job"]["attempt_count"] == 1
            with Session(database[1]) as db:
                document = db.get(Document, UUID(response.json()["id"]))
                key = document.storage_key
                assert document.ingestion_status == IngestionStatus.PARSED
                record = db.scalars(select(ParsedDocument)).one()
                assert record.source_content_hash == document.content_hash
                assert record.page_count == 2
                assert db.scalar(
                    select(ParsedElement.source_regions).order_by(ParsedElement.reading_order)
                )
            pending = request(api, "GET", uri + "/chunking").json()
            assert all(item["status"] == "pending" for item in pending["strategies"])
            unfinished = pending["strategies"][0]["id"]
            assert request(api, "GET", uri + f"/chunk-sets/{unfinished}/chunks").status_code == 409
            with Session(database[1], expire_on_commit=False) as db:
                assert dispatch_chunks(db, celery, settings, 10) == 2
            for _ in range(120):
                complete = request(api, "GET", uri + "/chunking").json()
                if all(
                    item["status"] in ("completed", "failed") for item in complete["strategies"]
                ):
                    break
                time.sleep(0.1)
            assert all(item["status"] == "completed" for item in complete["strategies"]), complete
            assert {item["strategy"] for item in complete["strategies"]} == {"fixed", "structure"}
            sets = request(api, "GET", uri + "/chunk-sets?page_size=1").json()
            assert sets["has_next"] and sets["items"][0]["id"] == unfinished
            other = workspace(api, "other")
            assert (
                request(
                    api,
                    "GET",
                    other + f"/documents/{document.id}/chunk-sets/{unfinished}/chunks",
                    "other",
                ).status_code
                == 404
            )
            add_member(database, path, "viewer", "viewer")
            assert request(api, "POST", uri + "/chunking/reprocess", "viewer").status_code == 403
            for item in complete["strategies"]:
                endpoint = uri + f"/chunk-sets/{item['id']}/chunks"
                result = request(api, "GET", endpoint + "?page_size=1", "viewer")
                assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
                body = result.json()
                assert body["parsed_document_id"] == complete["parsed_document_id"]
                first = body["items"][0]
                assert first["ordinal"] == 1 and first["page_numbers"]
                assert first["token_count"] == count(first["text"]) <= 480
                assert request(api, "GET", endpoint + "?page_size=26").status_code == 422
                with Session(database[1]) as db:
                    for part in first["source_segments"]:
                        if part["role"] == "separator":
                            assert part["parsed_element_ordinal"] is None
                            continue
                        element = db.get(ParsedElement, (record.id, part["parsed_element_ordinal"]))
                        expected = element.source_text[
                            part["element_text_start"] : part["element_text_end"]
                        ]
                        assert (
                            expected
                            == first["text"][part["chunk_text_start"] : part["chunk_text_end"]]
                        )
                if body["total"] > 1:
                    second = request(api, "GET", endpoint + "?page=2&page_size=1").json()
                    assert second["items"][0]["ordinal"] == 2
            with Session(database[1]) as db:
                report = compare(db, document.workspace_id, document.id, settings)
                assert report["source_content_hash"] == document.content_hash
                assert report["parser"] == {"name": "pymupdf", "library_version": "2.3"}
                assert all(
                    entry["uncovered_characters"] == 0 for entry in report["strategies"].values()
                )
                assert "Mass decreased" not in json.dumps(report)
                if output := os.getenv("VERITY_TEST_CHUNK_REPORT_PATH"):
                    Path(output).write_text(json.dumps(report, indent=2), encoding="utf-8")
            assert request(api, "DELETE", uri).status_code == 204
            assert storage.stat(key) is None
            with Session(database[1]) as db:
                for table in (
                    IngestionJob,
                    ParsedDocument,
                    ParsedPage,
                    ParsedElement,
                    ChunkSet,
                    DocumentChunk,
                ):
                    assert db.scalar(select(func.count()).select_from(table)) == 0
    finally:
        for item in storage.client.list_objects_v2(Bucket=bucket).get("Contents", []):
            storage.delete(item["Key"])
        storage.client.delete_bucket(Bucket=bucket)
        storage.close()
        celery.close()


def test_chunk_delivery_leases_atomicity_and_backfill(settings, database, ingest):
    api, storage, uri, _, job = ingest
    engine = database[1]

    class Offline:
        def send_task(self, name, *, args, task_id, retry):
            assert name == "verity.chunk_document" and len(args) == 1
            with Session(engine) as observer:
                assert observer.get(ChunkSet, UUID(args[0])).status == ChunkStatus.PENDING
            raise OperationalError("broker offline")

    with Session(engine, expire_on_commit=False) as db:
        assert run_job(db, storage, settings, job.id, "parse") == "parsed"
        with db.begin():
            baseline = db.scalars(select(ChunkSet).where(ChunkSet.strategy == "fixed")).one()
            structured = db.scalars(select(ChunkSet).where(ChunkSet.strategy == "structure")).one()
            db.delete(structured)
        assert enqueue_existing_chunks(db, settings, 10) == 1
        assert enqueue_existing_chunks(db, settings, 10) == 0
        with pytest.raises(IntegrityError), db.begin():
            db.execute(
                update(ChunkSet).where(ChunkSet.id == baseline.id).values(workspace_id=uuid4())
            )
        assert dispatch_chunks(db, Offline(), settings, 10) == 0
        with db.begin():
            assert db.get(ChunkSet, baseline.id).status == ChunkStatus.PENDING
            assert db.get(ChunkSet, baseline.id).dispatch_after > datetime.now(UTC)
            db.get(ChunkSet, baseline.id).max_attempts = 2

    def claim(_index):
        with Session(engine) as db:
            return claim_set(db, settings, baseline.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = [claim for claim in pool.map(claim, (1, 2)) if claim]
    assert len(claims) == 1
    stale = claims[0]
    assert request(api, "DELETE", uri).json()["error"]["code"] == "chunking_running"
    with Session(engine, expire_on_commit=False) as db:
        with db.begin():
            db.get(ChunkSet, baseline.id).lease_expires_at = datetime.now(UTC) - timedelta(
                seconds=1
            )
        assert recover(db, settings, 10) == 1
        assert recover(db, settings, 10) == 0
        assert generate_attempt(db, settings, stale) == "superseded"
        with db.begin():
            retry = db.get(ChunkSet, baseline.id)
            assert retry.status == ChunkStatus.RETRY_WAIT
            retry.available_at = datetime.now(UTC) - timedelta(seconds=1)

        def fail_insert(_connection, _cursor, statement, _parameters, _context, _many):
            if statement.startswith("INSERT INTO document_chunks"):
                raise SQLAlchemyError("private backend failure")

        event.listen(engine, "before_cursor_execute", fail_insert)
        try:
            assert run(db, settings, baseline.id) == "database_unavailable"
        finally:
            event.remove(engine, "before_cursor_execute", fail_insert)
        with db.begin():
            failed = db.get(ChunkSet, baseline.id)
            assert failed.status == ChunkStatus.FAILED and failed.attempt_count == 2
            assert db.scalar(select(func.count()).select_from(DocumentChunk)) == 0
    failure = request(api, "GET", uri + "/chunking").json()
    assert failure["strategies"][0]["failure_code"] == "database_unavailable"
    assert "private backend failure" not in str(failure)
    requeued = request(api, "POST", uri + "/chunking/reprocess")
    assert requeued.status_code == 202
    assert requeued.json()["strategies"][0]["attempt_count"] == 0
    with Session(engine, expire_on_commit=False) as db:
        assert run(db, settings, baseline.id) == "completed"
        assert run(db, settings, baseline.id) == "skipped"
        assert generate_attempt(db, settings, stale) == "superseded"
        with db.begin():
            assert db.scalar(select(func.count()).select_from(DocumentChunk)) > 0
            structure_id = db.scalar(select(ChunkSet.id).where(ChunkSet.strategy == "structure"))
        old_structure = claim_set(db, settings, structure_id)
        assert old_structure is not None
    reparse = request(api, "POST", uri + "/reprocess").json()
    replacement = UUID(reparse["latest_job"]["id"])
    with Session(engine, expire_on_commit=False) as db:
        assert run_job(db, storage, settings, replacement, "replacement") == "parsed"
        assert run(db, settings, baseline.id) == "skipped"
        assert generate_attempt(db, settings, old_structure) == "superseded"
        with db.begin():
            assert db.get(ChunkSet, baseline.id) is None
            assert db.scalar(select(func.count()).select_from(DocumentChunk)) == 0
    assert request(api, "GET", uri + f"/chunk-sets/{baseline.id}/chunks").status_code == 404
    current = request(api, "GET", uri + "/chunking").json()
    assert current["parsed_document_id"] != str(baseline.parsed_document_id)
    assert all(item["status"] == "pending" for item in current["strategies"])
