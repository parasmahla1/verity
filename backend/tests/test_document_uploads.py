import asyncio
from hashlib import sha256
from io import BytesIO
from tempfile import SpooledTemporaryFile

import pytest
from starlette.datastructures import Headers, UploadFile
from starlette.requests import Request

from app.core.exceptions import ApplicationError
from app.services.documents.uploads import MULTIPART_OVERHEAD, pdf_part, validate_pdf

PDF = b"%PDF-1.4\n% test bytes\n%%EOF\n"


def file(name="report.pdf", content=PDF, media="application/pdf"):
    return UploadFile(BytesIO(content), filename=name, headers=Headers({"Content-Type": media}))


@pytest.mark.parametrize(
    ("filename", "content", "media", "code"),
    [
        ("report.pdf", b"", "application/pdf", "empty_file"),
        ("report.txt", PDF, "application/pdf", "unsupported_file"),
        ("report.pdf", PDF, "text/html", "unsupported_file"),
        ("report.pdf", b"<script>PDF</script>", "application/pdf", "invalid_pdf"),
        ("../report.pdf", PDF, "application/pdf", "invalid_filename"),
        ("folder\\report.pdf", PDF, "application/pdf", "invalid_filename"),
        ("report\n.pdf", PDF, "application/pdf", "invalid_filename"),
        ("a" * 252 + ".pdf", PDF, "application/pdf", "invalid_filename"),
        ("report.pdf", PDF * 8, "application/pdf", "upload_too_large"),
    ],
)
def test_validate_pdf_failures(settings, filename, content, media, code):
    with pytest.raises(ApplicationError) as error:
        validate_pdf(
            file(filename, content, media),
            settings.model_copy(update={"max_document_size_bytes": 70}),
        )
    assert error.value.code == code


def test_valid_pdf_is_hashed_and_rewound(settings):
    result = validate_pdf(file("Résumé.PDF"), settings)
    assert result.filename == "Résumé.PDF"
    assert result.size == len(PDF)
    assert result.digest == sha256(PDF).hexdigest()
    assert result.stream.read() == PDF


def body_for(data: bytes, *, complete=True):
    body = (
        b'--doc\r\nContent-Disposition: form-data; name="file"; filename="report.pdf"\r\n'
        b"Content-Type: application/pdf\r\n\r\n" + data
    )
    return body + b"\r\n--doc--\r\n" if complete else body


def request_for(data: bytes, length=None):
    headers = [(b"content-type", b"multipart/form-data; boundary=doc")]
    if length is not None:
        headers.append((b"content-length", str(length).encode()))
    chunks = iter(data[start : start + 31] for start in range(0, len(data), 31))

    async def receive():
        chunk = next(chunks, None)
        return {"type": "http.request", "body": chunk or b"", "more_body": chunk is not None}

    return Request({"type": "http", "headers": headers}, receive)


@pytest.mark.parametrize(
    ("data", "length", "code"),
    [
        (body_for(PDF), None, None),
        (body_for(PDF), 10, "invalid_upload"),
        (body_for(PDF), 128 + MULTIPART_OVERHEAD + 1, "upload_too_large"),
        (body_for(PDF * 12), None, "upload_too_large"),
        (body_for(PDF * 12), 10, "upload_too_large"),
        (body_for(PDF, complete=False), None, "invalid_upload"),
    ],
)
def test_request_limits_and_temporary_file_cleanup(settings, monkeypatch, data, length, code):
    created = []

    def track(*args, **kwargs):
        stream = SpooledTemporaryFile(*args, **kwargs)  # noqa: SIM115 - owned by the parser
        created.append(stream)
        return stream

    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", track)
    limits = settings.model_copy(update={"max_document_size_bytes": 128})

    async def read():
        async with pdf_part(request_for(data, length), limits) as part:
            assert validate_pdf(part, limits).size == len(PDF)

    if code:
        with pytest.raises(ApplicationError) as error:
            asyncio.run(read())
        assert error.value.code == code
    else:
        asyncio.run(read())
    if length != 128 + MULTIPART_OVERHEAD + 1:
        assert created
    assert all(stream.closed for stream in created)
