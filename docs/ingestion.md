# Asynchronous PDF ingestion

The evidence viewer projects stored unrotated, crop-relative source boxes into the PDF.js viewport. [Coordinate contract](pdf-viewer.md#coordinates-and-rendering)

A successful upload commits its document row and a pending ingestion job in the same PostgreSQL transaction. The ingestion dispatcher periodically reserves eligible job deliveries and publishes their IDs to Celery after committing the reservation. Redis transports tasks. PostgreSQL records the latest document status, attempts, failures, and parsed results. An outage can delay delivery without reversing the upload. A delivery reservation expires, so a pending job can be published again even if the dispatcher stopped between reservation and publication.

## Job lifecycle

| Document state | Job state | Meaning |
| --- | --- | --- |
| `not_started` | None | The document predates automatic ingestion and can be enqueued. |
| `pending` | `pending` | An upload, backfill, or reprocess request committed a job. |
| `processing` | `running` | A worker claimed the job and its execution lease. |
| `retry_wait` | `retry_wait` | A transient failure or expired lease scheduled a retry. |
| `parsed` | `succeeded` | A validated representation committed with the outcome. |
| `failed` | `failed` | The failure is permanent or the attempt budget is exhausted. |

The database permits one active job per document. Worker claims serialize on the document row and issue a fresh claim token per attempt. The publication transaction checks the token, lease, storage state, and original hash. An expired or superseded attempt cannot replace the active representation. Duplicate deliveries skip jobs that already have an owner or a terminal outcome. Task payloads carry only a job UUID.

Transient storage and database failures and worker interruption are retried with exponential backoff and jitter. Corrupt PDFs, encrypted PDFs, exceeded parsing limits, and PDFs that require OCR fail with distinct sanitized codes. An OCR-required document remains available as a downloadable original. The dispatcher recovers expired claims and schedules bounded retries or marks exhausted attempts failed.

Owners and editors can reprocess an uploaded PDF. A previous successful representation remains available while a replacement is pending, running, or failed. A successful replacement atomically removes the previous snapshot. Job history remains until document deletion. While a job is running, deletion returns a conflict. A deletion that wins the document lock before a queued or retrying job does marks it terminal, preventing a later claim. Successful deletion cascades to parsed rows and job history.

## Parsers and provenance

The default PyMuPDF **2.3** parser inspects and extracts native PDF text. It saves text blocks, line and span positions, basic font information, and the PDF content order without inferring semantic labels. This mode is model-free. Column order in a PDF content stream can differ from visual reading order.

The optional Docling **2.159.2** parser uses local layout and TableFormer models to infer reading order, headings, paragraphs, lists, captions, and tables. It uses PyMuPDF for page geometry, text validation, and exact source spans when they can be matched uniquely. Table records preserve cell text, row and column starts and ends, header flags, page provenance, and available captions. Table text is ordered by row and column, using tabs between cells and line breaks between rows. An available single-region table box is linked to the entire table text with approximate provenance. If a detected table yields no cell text, available PyMuPDF text is marked supplemental without inferring cell relationships. PyMuPDF text from pages missing Docling text is also marked supplemental. A failed Docling conversion remains a failure for that provider.

The active snapshot stores parser name and version, its job configuration, the original SHA-256, and the representation version. `parsed_pages` and `parsed_elements` link to that snapshot. Composite foreign keys couple the result and job to the same document and workspace.

Source pages are numbered from one. Coordinates use PDF points, with the origin at the top-left of the unrotated visible crop. A bounding box is `[x0, y0, x1, y1]` with positive x to the right and positive y down. Each page stores its crop and media boxes, rotation, unrotated dimensions, and rotation matrix. Apply page rotation and then viewport scaling when mapping to a rendered viewer. PyMuPDF-native spans match the exact stored text slice. Docling regions are approximate when their coordinates and text offsets can be mapped reliably. Rotated or displaced crops require an exact PyMuPDF match for Docling region mapping.

Offsets count Unicode code points in the element's stored source text. They use half-open ranges `[start, end)`. Spans are joined with explicit line breaks and stored offsets point into that exact string. Separate regions preserve multi-line and multi-page evidence. Invalid geometry is omitted and recorded as a mapping limitation, without clamping. The representation preserves parser output and contains no additional normalized text that could invalidate offsets. PDF.js clients will need to convert code point offsets to JavaScript string offsets when necessary.

## API and document library

- `GET /api/v1/workspaces/{workspace_id}/documents/{document_id}/ingestion` returns the scoped status, latest job metadata and failure reason, and active parsed summary when available.
- `POST /api/v1/workspaces/{workspace_id}/documents/{document_id}/reprocess` returns HTTP 202 for a new job and HTTP 409 while a job is active.

The document list includes ingestion status and a sanitized failure code. The library polls every four seconds while visible records are queued, processing, or retrying. Processing details show parser versions, attempts, dates, and page, element, and character counts. Viewers can read progress. Owners and editors can request reprocessing. A successful parse queues both baseline strategies and, when enabled, the BGE-native configurations for downstream indexing. Processing details report the stages separately. [Chunking and provenance](chunking.md)

## Operator commands

Run `make dev` and `make migrate` to start the dispatcher and Celery worker and apply `0004_ingestion`. Existing uploaded PDFs stay `not_started` when migrated. Enqueue them in small batches when ready.

```bash
docker compose exec -T ingestion-dispatcher python -m app.services.ingestion.dispatch --enqueue-existing --limit 25
docker compose exec -T ingestion-dispatcher python -m app.services.ingestion.dispatch
```

The second command recovers expired leases, dispatches eligible jobs, and reports inconsistent document states. Storage lifecycle recovery remains separate. [Upload and deletion recovery](documents.md)

### Optional Docling setup

The Compose worker mounts the persistent model cache read-only. Populate it explicitly before selecting Docling.

```bash
INSTALL_DOCLING=1 docker compose run --build --rm --no-deps docling-models
INSTALL_DOCLING=1 DOCUMENT_PARSER_PROVIDER=docling DOCUMENT_PARSE_MEMORY_MIB=6144 INGESTION_WORKER_MEMORY_LIMIT=5g CELERY_CONCURRENCY=1 make dev
make migrate
```

For a standalone worker, install the locked optional dependencies with `uv sync --project backend --locked --extra docling`. Run `python -m app.services.ingestion.models` from the backend environment with a writable `DOCLING_ARTIFACTS_PATH`, then start the worker and API with that path and provider selected. Models download in the setup step. Worker parser processes use the prepared files offline with OCR and remote services disabled. Ensure models and parser versions remain available until previously queued jobs complete.

## Limits and verification

Defaults include 100 pages, 500,000 characters, 5,000 elements, a 60-second parser timeout, 1 GiB of parser address space on Linux, and three attempts. There is a 32 MiB parsed-output ceiling. The task has 100-second soft and 120-second hard limits, shorter than the 150-second lease. Compose defaults to one worker process, a bounded temporary filesystem, and a 1.5 GiB worker memory limit. Set a larger address-space and worker memory budget for Docling.

The worker streams the original from private storage to a per-attempt directory, recomputes its checksum, and closes and removes temporary resources on ordinary termination. The parser child receives a minimal environment and no database, S3, or Clerk credentials. CPU, output size, and Linux address-space limits apply. On Linux the parser child is terminated if its parent dies. A hard-killed task can leave files until the worker container is recreated, which clears its temporary filesystem. These controls limit resource use. Native parser bugs and malicious PDFs remain risks, and comprehensive malware scanning and a hardened sandbox are future work.

Run `make test` for normal checks. PostgreSQL fixtures use `VERITY_TEST_DATABASE_URL`. The real Celery test also uses `VERITY_TEST_REDIS_URL` and the isolated MinIO variables documented in the document guide. The separately marked Docling fixture uses local model assets.

```bash
VERITY_TEST_DOCLING_MODELS=/path/to/models uv run --project backend --locked --extra docling pytest backend/tests/test_pdf_ingestion.py -m docling
```
