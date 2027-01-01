import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from threading import Event
from uuid import UUID, uuid4

import pytest
from botocore.response import StreamingBody
from fastapi import Header
from fastapi.testclient import TestClient
from sqlalchemy import delete, event, insert, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.auth import authenticate
from app.main import create_app
from app.models.documents import Document, StorageStatus
from app.models.workspaces import User, Workspace, WorkspaceMember
from app.services.documents import lifecycle
from app.services.storage import PDF_TYPE, ObjectMetadata, S3Storage, StorageError

pytestmark = pytest.mark.integration
PDF = b"%PDF-1.4\n% document fixture\n%%EOF\n"
OTHER = b"%PDF-1.5\n% separate fixture\n%%EOF\n"


class FakeStorage:
    def __init__(self):
        self.objects = {}
        self.fail_upload = False
        self.fail_delete = False
        self.puts = 0
        self.opened = []
        self.interrupt = False

    def put_pdf(self, key, body, size, content_hash):
        self.puts += 1
        if self.fail_upload:
            raise StorageError()
        self.objects.setdefault(key, body.read())
        if self.interrupt:
            raise StorageError()

    def stat(self, key):
        if key in self.objects:
            value = self.objects[key]
            return ObjectMetadata(len(value), PDF_TYPE, sha256(value).hexdigest())
        return None

    def download(self, key):
        if key not in self.objects:
            raise StorageError()
        value = self.objects[key]
        raw = BytesIO(value)
        self.opened.append(raw)
        return self.stat(key), StreamingBody(raw, len(value))

    def delete(self, key):
        if self.fail_delete:
            raise StorageError()
        self.objects.pop(key, None)


@pytest.fixture
def api(settings, database):
    with api_client(settings, database) as client:
        yield client


def api_client(settings, database):
    app = create_app(settings.model_copy(update={"database_url": database[0]}))

    def identity(x_test_user: str = Header()):
        return f"user_{x_test_user}"

    app.dependency_overrides[authenticate] = identity
    return TestClient(app)


def request(api, method, route, user="owner", *, headers=None, **kwargs):
    return api.request(
        method, f"/api/v1{route}", headers={"X-Test-User": user} | (headers or {}), **kwargs
    )


def workspace(api, user="owner"):
    created = request(api, "POST", "/workspaces", user, json={"name": "Research"})
    assert created.status_code == 201, created.text
    return f"/workspaces/{created.json()['id']}"


def upload(api, path, data=PDF, filename="Report.pdf", user="owner"):
    return request(
        api, "POST", path + "/documents", user, files={"file": (filename, data, PDF_TYPE)}
    )


def record(database, document_id=None):
    with Session(database[1]) as db:
        if document_id:
            return db.get(Document, UUID(document_id))
        return db.scalars(select(Document)).one()


def add_member(database, path, user, role):
    with Session(database[1]) as db, db.begin():
        workspace_id = UUID(path.rsplit("/", 1)[1])
        account = User(clerk_user_id=f"user_{user}")
        db.add(account)
        db.flush()
        db.add(WorkspaceMember(workspace_id=workspace_id, user_id=account.id, role=role))


@pytest.fixture
def storage(api):
    fake = FakeStorage()
    api.app.state.storage = fake
    return fake


def test_lifecycle_search_dedup_and_workspace_deletion(api, database, storage):
    path = workspace(api)
    created = upload(api, path, filename="Résumé.pdf")
    assert created.status_code == 201, created.text
    data = created.json()
    assert data["ingestion_status"] == "pending" and data["storage_status"] == "uploaded"
    assert data["size_bytes"] == len(PDF) and data["uploaded_at"]
    assert not {"storage_key", "content_hash"} & data.keys()
    uri = f"{path}/documents/{data['id']}"
    row = record(database)
    assert row.content_hash == sha256(PDF).hexdigest()
    assert row.storage_key == f"workspaces/{row.workspace_id}/documents/{row.id}/original.pdf"
    assert request(api, "GET", uri).json() == data
    duplicated = upload(api, path, filename="Other name.pdf")
    assert duplicated.status_code == 409
    assert duplicated.json()["error"]["details"]["document_id"] == data["id"]
    assert len(storage.objects) == storage.puts == 1
    assert upload(api, path, OTHER, filename="Résumé.pdf").status_code == 201
    separate = workspace(api, "stranger")
    assert upload(api, separate, user="stranger").status_code == 201

    response = request(api, "PATCH", uri, json={"name": "Quarterly % review"})
    assert response.status_code == 200
    assert response.json()["original_filename"] == "Résumé.pdf"
    assert request(api, "PATCH", uri, json={"storage_key": "forbidden"}).status_code == 422
    assert record(database, data["id"]).storage_key == row.storage_key
    assert record(database, data["id"]).content_hash == row.content_hash

    page = request(api, "GET", f"{path}/documents?page_size=1").json()
    assert len(page["items"]) == 1 and page["has_more"]
    later = request(api, "GET", f"{path}/documents?page_size=1&page=2").json()
    assert page["items"][0]["id"] != later["items"][0]["id"] and not later["has_more"]
    assert request(api, "GET", f"{path}/documents?q=%25").json()["items"][0]["id"] == data["id"]
    assert request(api, "GET", f"{path}/documents?page_size=101").status_code == 422

    head = request(api, "HEAD", uri + "/download")
    assert head.status_code == 200 and head.content == b""
    response = request(api, "GET", uri + "/download")
    assert response.content == PDF
    assert response.headers["cache-control"] == "private, no-store"
    assert "R%C3%A9sum%C3%A9.pdf" in response.headers["content-disposition"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert storage.opened[0].closed
    assert request(api, "DELETE", path).json()["error"]["code"] == "workspace_has_documents"
    assert request(api, "DELETE", uri).status_code == 204
    assert request(api, "DELETE", uri).status_code == 404
    assert upload(api, path).status_code == 201
    for doc in request(api, "GET", path + "/documents").json()["items"]:
        assert request(api, "DELETE", f"{path}/documents/{doc['id']}").status_code == 204
    assert request(api, "DELETE", path).status_code == 204


def test_roles_cross_workspace_and_removed_members(api, database, storage):
    path = workspace(api)
    foreign = workspace(api, "foreign")
    for user in ("viewer", "editor"):
        add_member(database, path, user, user)
    created = upload(api, path, user="editor")
    assert created.status_code == 201
    doc_id = created.json()["id"]
    uri = f"{path}/documents/{doc_id}"
    assert request(api, "GET", path + "/documents", "viewer").status_code == 200
    assert request(api, "GET", uri, "viewer").status_code == 200
    assert request(api, "GET", uri + "/download", "viewer").content == PDF
    assert upload(api, path, user="viewer").status_code == 403
    assert request(api, "PATCH", uri, "viewer", json={"name": "Forbidden"}).status_code == 403
    assert request(api, "DELETE", uri, "viewer").status_code == 403
    assert request(api, "GET", path + "/documents", "foreign").status_code == 404
    assert request(api, "GET", foreign + "/documents", "editor").status_code == 404
    for method, suffix in (("GET", ""), ("PATCH", ""), ("DELETE", ""), ("GET", "/download")):
        body = {"json": {"name": "Forbidden"}} if method == "PATCH" else {}
        assert (
            request(
                api, method, f"{foreign}/documents/{doc_id}{suffix}", "foreign", **body
            ).status_code
            == 404
        )

    member = next(
        row for row in request(api, "GET", path + "/members").json() if row["role"] == "viewer"
    )
    assert request(api, "DELETE", f"{path}/members/{member['id']}").status_code == 204
    assert request(api, "GET", uri + "/download", "viewer").status_code == 404
    assert request(api, "PATCH", uri, "editor", json={"name": "Edited"}).status_code == 200
    assert request(api, "DELETE", uri, "editor").status_code == 204


def test_anonymous_request_is_rejected_without_reading_upload_body(api):
    app = api.app
    app.dependency_overrides.pop(authenticate)

    def send():
        pytest.fail("The route accepted an unauthenticated upload body.")
        yield b""

    result = api.post(f"/api/v1/workspaces/{uuid4()}/documents", content=send())
    assert result.status_code == 401


def test_concurrent_upload_and_recovery_do_not_interfere(api, database, storage, monkeypatch):
    path = workspace(api)
    started = Event()
    finish = Event()
    put_pdf = storage.put_pdf

    def blocked(*args):
        started.set()
        assert finish.wait(timeout=10)
        put_pdf(*args)

    monkeypatch.setattr(storage, "put_pdf", blocked)
    with ThreadPoolExecutor(max_workers=2) as executor:
        future = executor.submit(upload, api, path)
        try:
            assert started.wait(timeout=10)
            row = record(database)
            outcome = lifecycle.reconcile_document(
                database[1],
                storage,
                row.workspace_id,
                row.id,
                row.content_hash,
                datetime.now(UTC) + timedelta(seconds=1),
                api.app.state.settings,
            )
            assert outcome == "active"
            conflict = executor.submit(upload, api, path).result(timeout=10)
            assert conflict.status_code == 409
            assert conflict.json()["error"]["details"]["document_id"] == str(row.id)
            assert request(api, "DELETE", path).status_code == 409
        finally:
            finish.set()
        assert future.result(timeout=10).status_code == 201
    assert storage.puts == len(storage.objects) == 1


def recover(api, database, storage, row):
    return lifecycle.reconcile_document(
        database[1],
        storage,
        row.workspace_id,
        row.id,
        row.content_hash,
        datetime.now(UTC) + timedelta(seconds=1),
        api.app.state.settings,
    )


def test_storage_failures_keep_reservations_recoverable(api, database, storage):
    path = workspace(api)
    storage.fail_upload = True
    assert upload(api, path).status_code == 503
    row = record(database)
    uri = f"{path}/documents/{row.id}"
    assert row.storage_status == StorageStatus.UPLOAD_FAILED
    assert not storage.objects
    assert request(api, "GET", uri + "/download").status_code == 409
    assert request(api, "DELETE", path).status_code == 409
    assert recover(api, database, storage, row) == "upload_missing"

    storage.fail_upload = False
    assert upload(api, path).json()["id"] == str(row.id)
    storage.fail_delete = True
    assert request(api, "DELETE", uri).status_code == 503
    assert record(database).storage_status == StorageStatus.DELETE_FAILED
    assert request(api, "GET", uri + "/download").status_code == 409
    assert request(api, "DELETE", path).status_code == 409
    storage.fail_delete = False
    assert recover(api, database, storage, row) == "removed"
    assert recover(api, database, storage, row) == "skipped"
    assert not storage.objects
    assert request(api, "DELETE", path).status_code == 204


def test_uncertain_upload_and_missing_object_deletion(api, database, storage):
    path = workspace(api)
    storage.interrupt = True
    assert upload(api, path).status_code == 503
    row = record(database)
    uri = f"{path}/documents/{row.id}"
    assert storage.objects[row.storage_key] == PDF
    assert request(api, "GET", uri + "/download").status_code == 409
    assert recover(api, database, storage, row) == "finalized"
    assert recover(api, database, storage, row) == "skipped"
    assert request(api, "GET", uri + "/download").content == PDF
    storage.objects.clear()
    assert request(api, "GET", uri + "/download").status_code == 503
    assert request(api, "DELETE", uri).status_code == 204


def test_database_failure_before_and_after_upload(api, database, storage, monkeypatch):
    path = workspace(api)
    reserve = lifecycle.reserve_document

    def broken_reservation(*args, **kwargs):
        reserve(*args, **kwargs)
        args[0].flush()
        raise SQLAlchemyError("reservation commit failed")

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, "reserve_document", broken_reservation)
        assert upload(api, path).status_code == 500
    assert not storage.objects
    assert request(api, "GET", path + "/documents").json()["items"] == []

    def broken_finalization(*args, **kwargs):
        raise SQLAlchemyError("finalization commit failed")

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, "finalize_upload", broken_finalization)
        assert upload(api, path).status_code == 503
    row = record(database)
    assert row.storage_status == StorageStatus.UPLOADING
    assert row.storage_key in storage.objects
    assert request(api, "DELETE", path).status_code == 409
    assert recover(api, database, storage, row) == "finalized"


def test_database_failure_after_storage_deletion(api, database, storage):
    path = workspace(api)
    assert upload(api, path).status_code == 201
    row = record(database)
    uri = f"{path}/documents/{row.id}"

    def fail_delete(session, *_args):
        if any(isinstance(item, Document) for item in session.deleted):
            raise SQLAlchemyError("delete commit failed")

    event.listen(Session, "before_flush", fail_delete)
    try:
        assert request(api, "DELETE", uri).status_code == 503
    finally:
        event.remove(Session, "before_flush", fail_delete)
    assert not storage.objects
    assert record(database).storage_status == StorageStatus.DELETING
    assert recover(api, database, storage, row) == "removed"
    assert recover(api, database, storage, row) == "skipped"


def test_storage_constraints_from_postgresql(api, database, storage):
    path = workspace(api)
    assert upload(api, path).status_code == 201
    row = record(database)
    with Session(database[1]) as db:
        with pytest.raises(IntegrityError):
            db.execute(update(Document).where(Document.id == row.id).values(size_bytes=0))
        db.rollback()
        with pytest.raises(IntegrityError):
            db.execute(delete(Workspace).where(Workspace.id == row.workspace_id))
        db.rollback()
        with pytest.raises(IntegrityError):
            db.execute(
                insert(Document).values(
                    id=uuid4(),
                    workspace_id=row.workspace_id,
                    uploaded_by=row.uploaded_by,
                    name=row.name,
                    original_filename=row.original_filename,
                    storage_key=row.storage_key + ".other",
                    content_hash=row.content_hash,
                    size_bytes=row.size_bytes,
                    content_type=row.content_type,
                    storage_status=StorageStatus.UPLOADING,
                )
            )


def real_pdf() -> bytes:
    """Build a one-page PDF that rolls over the parser's in-memory spool."""
    data = b"%PDF-1.4\n"
    offsets = []
    stream = b"% document test padding\n" * 50000
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 120 90] /Contents 4 0 R >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream",
    )
    for number, body in enumerate(objects, start=1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(data)
    data += b"xref\n0 5\n0000000000 65535 f \n"
    data += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return data + f"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def test_real_minio_happy_path_privacy_and_consistency(settings, database):
    import httpx2
    from pydantic import SecretStr

    endpoint = os.getenv("VERITY_TEST_S3_ENDPOINT")
    if not endpoint:
        pytest.skip("Set VERITY_TEST_S3_ENDPOINT to enable the independent MinIO test")
    access = os.getenv("VERITY_TEST_S3_ACCESS_KEY")
    secret = os.getenv("VERITY_TEST_S3_SECRET_KEY")
    assert access and secret
    bucket = f"verity-it-{uuid4().hex}"
    configured = settings.model_copy(
        update={
            "s3_endpoint_url": endpoint,
            "s3_bucket": bucket,
            "s3_access_key_id": SecretStr(access),
            "s3_secret_access_key": SecretStr(secret),
        }
    )
    data = real_pdf()
    assert len(data) > 1024 * 1024
    s3 = S3Storage(configured)
    s3.ensure_bucket()
    try:
        with api_client(configured, database) as client:
            path = workspace(client)
            created = upload(client, path, data)
            assert created.status_code == 201, created.text
            row = record(database)
            assert lifecycle.metadata_matches(row, s3.stat(row.storage_key))
            assert upload(client, path, data).status_code == 409
            uri = f"{path}/documents/{row.id}"
            assert request(client, "GET", uri + "/download").content == data
            preview = uri + "/content"
            complete = request(client, "GET", preview)
            assert complete.status_code == 200 and complete.content == data
            assert complete.headers["content-type"] == PDF_TYPE
            assert complete.headers["content-disposition"] == "inline"
            assert complete.headers["cache-control"] == "private, no-store"
            assert complete.headers["accept-ranges"] == "bytes"
            head = request(client, "HEAD", preview, headers={"Range": "bytes=0-1"})
            assert head.status_code == 200 and head.content == b""
            assert int(head.headers["content-length"]) == len(data)
            for value, start, end in (
                ("bytes=7-40", 7, 40),
                (f"bytes={len(data) - 22}-", len(data) - 22, len(data) - 1),
                ("bytes=-31", len(data) - 31, len(data) - 1),
            ):
                partial = request(
                    client,
                    "GET",
                    preview,
                    headers={"Range": value, "If-Range": head.headers["etag"]},
                )
                assert partial.status_code == 206 and partial.content == data[start : end + 1]
                assert partial.headers["content-range"] == f"bytes {start}-{end}/{len(data)}"
                assert int(partial.headers["content-length"]) == end - start + 1
            for value in (f"bytes={len(data)}-", "bytes=0-1,3-4", "bytes=x-1", "bytes=-0"):
                rejected = request(client, "GET", preview, headers={"Range": value})
                assert rejected.status_code == 416
                assert rejected.headers["content-range"] == f"bytes */{len(data)}"
            changed = request(
                client, "GET", preview, headers={"Range": "bytes=0-1", "If-Range": '"older"'}
            )
            assert changed.status_code == 200 and changed.content == data
            assert request(client, "GET", preview, "other").status_code == 404
            response = httpx2.get(f"{endpoint.rstrip('/')}/{bucket}/{row.storage_key}", timeout=5)
            assert response.status_code == 403
            assert request(client, "DELETE", uri).status_code == 204
            assert s3.stat(row.storage_key) is None
            assert request(client, "GET", preview).status_code == 404
            assert upload(client, path, data).status_code == 201
    finally:
        for item in s3.client.list_objects_v2(Bucket=bucket).get("Contents", []):
            s3.delete(item["Key"])
        s3.client.delete_bucket(Bucket=bucket)
        s3.close()
