import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from typing import BinaryIO
from unicodedata import category, normalize

from anyio import fail_after
from python_multipart.multipart import parse_options_header
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect, Request

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.services.storage import PDF_TYPE

MULTIPART_OVERHEAD = 64 * 1024
MAX_PART_HEADERS = 8 * 1024
PDF_SIGNATURE = re.compile(rb"%PDF-[0-9]\.[0-9](?:\r|\n)")


def upload_too_large() -> ApplicationError:
    return ApplicationError(413, "upload_too_large", "The upload exceeds the document size limit.")


def invalid_upload() -> ApplicationError:
    return ApplicationError(400, "invalid_upload", "Send one complete PDF in the file field.")


def checked_filename(value: str) -> str:
    filename = normalize("NFC", value.strip())
    if (
        not filename
        or len(filename.encode("utf-8")) > 255
        or any(char in "/\\" or category(char).startswith("C") for char in filename)
    ):
        raise ApplicationError(
            422, "invalid_filename", "Use a filename without paths or control characters."
        )
    if not filename.casefold().endswith(".pdf") or len(filename) == 4:
        raise ApplicationError(415, "unsupported_file", "Only PDF documents are supported.")
    return filename


@dataclass(frozen=True)
class ValidatedUpload:
    filename: str
    stream: BinaryIO
    size: int
    digest: str


class UploadParser(MultiPartParser):
    def __init__(self, request: Request, settings: Settings) -> None:
        self.file_bytes = 0
        self.header_bytes = 0
        self.complete = False
        self.limit = settings.max_document_size_bytes
        super().__init__(
            request.headers, limited_body(request, settings), max_files=1, max_fields=0
        )

    def count_header(self, length: int) -> None:
        self.header_bytes += length + 1
        if self.header_bytes > MAX_PART_HEADERS:
            raise invalid_upload()

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self.count_header(end - start)
        super().on_header_field(data, start, end)

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self.count_header(end - start)
        super().on_header_value(data, start, end)

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        self.file_bytes += end - start
        if self.file_bytes > self.limit:
            raise upload_too_large()
        super().on_part_data(data, start, end)

    def on_end(self) -> None:
        self.complete = True

    def close_files(self) -> None:
        # A truncated part can have an open spool without ever appearing in FormData.
        for stream in self._files_to_close_on_error:
            stream.close()


async def limited_body(request: Request, settings: Settings) -> AsyncIterator[bytes]:
    limit = settings.max_document_size_bytes + MULTIPART_OVERHEAD
    lengths = request.headers.getlist("content-length")
    declared = None
    if lengths:
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,20}", lengths[0]):
            raise invalid_upload()
        declared = int(lengths[0])
        if declared > limit:
            raise upload_too_large()

    received = 0
    block_size = settings.document_upload_chunk_size
    async for chunk in request.stream():
        received += len(chunk)
        if received > limit:
            raise upload_too_large()
        for start in range(0, len(chunk), block_size):
            yield chunk[start : start + block_size]
    if declared is not None and declared != received:
        raise invalid_upload()


@asynccontextmanager
async def pdf_part(request: Request, settings: Settings) -> AsyncIterator[UploadFile]:
    media_type, options = parse_options_header(request.headers.get("content-type", ""))
    if media_type != b"multipart/form-data":
        raise ApplicationError(415, "multipart_required", "Send a multipart PDF upload.")
    boundary = options.get(b"boundary", b"")
    if not 1 <= len(boundary) <= 70 or any(char < 32 or char > 126 for char in boundary):
        raise invalid_upload()
    parser = UploadParser(request, settings)
    try:
        try:
            with fail_after(120):
                form = await parser.parse()
        except (MultiPartException, ClientDisconnect):
            raise invalid_upload() from None
        except TimeoutError:
            raise ApplicationError(408, "upload_timed_out", "The upload took too long.") from None
        file = form.get("file")
        if not parser.complete or not isinstance(file, UploadFile):
            raise invalid_upload()
        yield file
    finally:
        parser.close_files()


def validate_pdf(file: UploadFile, settings: Settings) -> ValidatedUpload:
    filename = checked_filename(file.filename or "")
    media_type, _ = parse_options_header(file.content_type or "")
    if media_type != PDF_TYPE.encode("ascii"):
        raise ApplicationError(
            415, "unsupported_file", "The file must declare an application/pdf type."
        )

    hasher = sha256()
    size = 0
    while chunk := file.file.read(settings.document_upload_chunk_size):
        if size == 0 and not PDF_SIGNATURE.match(chunk):
            raise ApplicationError(
                415, "invalid_pdf", "The file does not start with a PDF signature."
            )
        size += len(chunk)
        if size > settings.max_document_size_bytes:
            raise upload_too_large()
        hasher.update(chunk)
    if size == 0:
        raise ApplicationError(422, "empty_file", "The selected PDF is empty.")
    file.file.seek(0)
    return ValidatedUpload(filename, file.file, size, hasher.hexdigest())
