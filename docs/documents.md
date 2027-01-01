# Workspace document library

**Preview** loads the checked original through the authenticated content route. **Download** uses the attachment route. [Private PDF viewer and byte ranges](pdf-viewer.md)

Open **Documents** in a workspace to browse and search PDF metadata. Owners and editors can upload, rename, and delete PDFs. Viewers can list, inspect, and download them. Every request checks current workspace membership and permission in FastAPI. Document lookups include both the workspace ID and the document ID.

| Permission | Owner | Editor | Viewer |
| --- | --- | --- | --- |
| List and read metadata | Yes | Yes | Yes |
| Download uploaded PDFs | Yes | Yes | Yes |
| Upload, rename, or delete | Yes | Yes |  |

## API

All paths below are relative to `/api/v1/workspaces/{workspace_id}` and require a Clerk bearer token.

| Method and path | Behavior |
| --- | --- |
| `POST /documents` | Accept one multipart `file` and return the stored document with HTTP 201 |
| `GET /documents` | List metadata using `page`, `page_size` (maximum 100), `q` for a literal case-insensitive name search, and optional `storage_status` |
| `GET /documents/{document_id}` | Read the metadata and storage state |
| `PATCH /documents/{document_id}` | Change the display name using `{"name":"New name"}` |
| `GET /documents/{document_id}/download` | Stream an uploaded PDF as an attachment |
| `HEAD /documents/{document_id}/download` | Check authorization and availability before starting a browser download |
| `DELETE /documents/{document_id}` | Remove the private object and its metadata, then return HTTP 204 |

Listing orders by creation time and ID. Workspace roles lacking permission receive HTTP 403. Inaccessible workspace or document IDs receive HTTP 404. Duplicate content returns HTTP 409 with `error.details.document_id` when the authorized request finds a reservation. Upload-boundary errors include HTTP 400 for incomplete multipart data, HTTP 413 for size limits, and HTTP 415 for unsupported content. Unconfirmed storage operations surface HTTP 503 and retain their database state. A repeated delete after completed cleanup returns HTTP 404.

## Validation and storage

The browser sends multipart uploads directly to FastAPI so Next.js does not buffer the body. It uses real transfer progress and limits concurrent requests. The body reader caps actual received bytes at the file limit plus 64 KiB of multipart overhead, limits multipart headers, and verifies declared length when present. The parser accepts one file, limits actual file bytes, closes partial spools, and bounds concurrent uploads per API process. Spools keep up to 1 MiB in memory and roll larger files to temporary disk. The API checks the filename, the declared PDF media type, and the leading PDF signature. It hashes in chunks, rewinds the spool, and sends the file from that spool.

Revision `0003_documents` adds document UUIDs, workspace and uploader foreign keys, names, content type, size, SHA-256, storage key, timestamps, and independent storage and ingestion states. A unique index on workspace and content hash protects deduplication across all lifecycle states. A failed reservation can be retried in place. Identical bytes in separate workspaces have separate objects. Rename changes only the display name. List and reconciliation queries have dedicated indexes.

Objects live at `workspaces/{workspace_id}/documents/{document_id}/original.pdf` in the private bucket. The server generates all identifiers. A create-only S3 PUT includes the checksum and size metadata. A subsequent HEAD confirms the stored metadata before availability. The authenticated same-origin download route streams the bytes with an encoded attachment filename, a no-store cache policy, and content sniffing disabled. MinIO and the API close streams on termination. A read already authorized and started can finish while a later deletion or membership change takes effect.

## Lifecycle and recovery

| State | Meaning and next steps |
| --- | --- |
| `uploading` | A durable reservation exists. Transfer and database finalization may still be in progress. |
| `uploaded` | S3 confirmed the stored file and the database committed availability. |
| `upload_failed` | The transfer or verification failed. Retry the same file in place once any uncertain operation settles. |
| `deleting` | Downloads are disabled. The object or database record may still need cleanup. |
| `delete_failed` | Object removal could not be confirmed. Retry deletion or run reconciliation. |

An advisory lock serializes upload, delete, and reconciliation for each workspace and content digest. Transactions record intent before S3 I/O and finalize afterward. The lock pins a PostgreSQL connection, with the transaction idle during transfer. Workspace deletion is blocked while any document record exists and the foreign key enforces that restriction. Completed document deletion removes the row, so the same PDF can be uploaded again with a new object key.

Run reconciliation after an interruption or storage failure.

```bash
docker compose exec -T backend python -m app.services.documents.recover
docker compose exec -T backend python -m app.services.documents.recover --document-id DOCUMENT_UUID
```

The command checks stale records and skips live operations. Matching objects finalize interrupted uploads. Missing or mismatched uploads remain visible as failed reservations. A mismatched object must be removed through the document delete operation before uploading fresh bytes. Pending deletions resume or complete if the object has already gone. The targeted form can reinspect a failed reservation. An unconfirmed operation retains its row for another run.

A storage timeout can leave the remote result uncertain. The default five-minute settling interval gives outstanding remote work time to finish before reconciliation or an uncertain upload retry or deletion. It cannot guarantee that a remote service has stopped indefinitely delayed work. Avoid out-of-band object changes and use a private, unversioned bucket for the current deletion policy. A cancelled transfer may have completed on the server. Refresh the library before retrying.

## Configuration and verification

| Setting | Default |
| --- | --- |
| `MAX_DOCUMENT_SIZE_BYTES` | 26,214,400 (25 MiB) |
| `DOCUMENT_UPLOAD_CHUNK_SIZE` | 65,536 bytes |
| `DOCUMENT_UPLOAD_CONCURRENCY` | Three per API process and per browser batch |
| `STORAGE_OPERATION_TIMEOUT` | Ten seconds per storage I/O timeout |
| `DOCUMENT_RECOVERY_MIN_AGE_SECONDS` | 300 seconds |
| `VERITY_UPLOAD_API_URL` | Browser-reachable FastAPI origin, using the published API port in Compose |

The web server receives the public API origin and size and concurrency limits. Include the web origin in `CORS_ALLOWED_ORIGINS` for direct uploads. The FastAPI limits are authoritative.

Use `make dev` and `make migrate`, then sign in, open a workspace, and upload a PDF. Upload the same bytes again to check deduplication, rename the original, and download it. Delete it before deleting the workspace. `make smoke` checks the development infrastructure. `make test` runs automated checks.

Set `VERITY_TEST_DATABASE_URL` for isolated PostgreSQL tests. Set `VERITY_TEST_S3_ENDPOINT`, `VERITY_TEST_S3_ACCESS_KEY`, and `VERITY_TEST_S3_SECRET_KEY` for the real MinIO test. Use a test-only MinIO instance. The test creates and removes a randomly named bucket. CI provisions isolated PostgreSQL, Redis, and MinIO for the broker and storage workflows.

The signature check is preliminary. The library treats every uploaded PDF as untrusted and serves it as an attachment. After storage finalization, the PDF enters asynchronous ingestion. Deletion is blocked during an active parsing, chunk generation or embedding attempt. Malware scanning, a hardened sandbox, and indexing are future work. [Parsing and processing states](ingestion.md)
