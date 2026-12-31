# Verity architecture

## Runtime boundaries

```mermaid
flowchart LR
    Browser --> Web[Next.js]
    Web --> API[FastAPI]
    API --> DB[(PostgreSQL and pgvector)]
    API --> S3[(S3-compatible storage)]
    API --> Redis[(Redis)]
    Web --> Clerk[Clerk]
    API --> Clerk
    DB --> Dispatcher[Ingestion dispatcher]
    Dispatcher --> Redis
    Redis <--> Worker[Celery worker]
    Worker --> DB
    Worker --> S3
    Redis <--> Embeddings[Embedding worker]
    Embeddings --> DB
```

| Component | Responsibility |
| --- | --- |
| Next.js | Render the interface, manage Clerk sessions, and forward bearer tokens to FastAPI from same-origin server routes. |
| FastAPI | Own the HTTP contract, request correlation, error responses, settings, and infrastructure lifecycles. Organize product logic in application services as domains are introduced. |
| Ingestion dispatcher | Recover expired parsing and chunking claims and publish eligible work IDs from PostgreSQL to Redis. |
| Celery worker | Run background jobs using the same Python package as the API. The diagnostic task exercises dispatch, worker execution, and result retrieval. |
| PostgreSQL | Own user, workspace, membership, invitation, and document state, plus future vector indexes. Apply schema changes via Alembic. |
| Redis | Carry queued Celery tasks and diagnostic results in separate logical databases. Future caching can use a distinct configuration. |
| S3-compatible storage | Hold original PDFs in private buckets. Local MinIO starts with an authenticated bucket initializer and private defaults. |

The API, worker, and dispatcher run as separate processes within the same application boundary. The API translates HTTP requests into application operations. Services encapsulate business rules, and repositories encapsulate persistence. The SQLAlchemy session dependency closes each session and leaves transaction ownership with the application operation.

The liveness probe depends on the running API process. Readiness checks PostgreSQL, Redis, and authenticated access to the configured S3 bucket concurrently. Driver timeouts bound normal failures and a three-second response deadline caps waiting. Concurrent requests share pending probes to limit work during outages. The API logs structured request metadata and dependency error types, and returns coarse health states and correlation IDs to the client. Bucket privacy is enforced by local provisioning defaults and checked by the Compose smoke test.

## Identity and tenant isolation

Clerk manages authentication and verified email identities. FastAPI validates Clerk sessions and provisions users with application UUIDs. Workspace IDs identify tenants. The API gets the effective role from PostgreSQL membership and scopes member and invitation lookups to that workspace. PostgreSQL constraints protect uniqueness and valid roles, and workspace row locks serialize changes to ownership and membership. [Authorization details and API endpoints](authorization.md)

## Documents and private storage

The document library stores original PDFs under server-generated workspace and document keys. A durable PostgreSQL reservation and a per-content advisory lock coordinate each upload or deletion. Database transactions end before storage I/O. Uploaded files become downloadable after S3 metadata verification and database finalization. Interrupted operations remain visible until retried or reconciled, and pending document records block workspace deletion. [Document management and recovery](documents.md)

## Document ingestion

The upload transaction records a pending ingestion job alongside successful storage finalization. A dispatcher polls PostgreSQL, recovers expired attempts, and publishes job IDs to Celery. The worker claims a lease, retrieves the private PDF, validates its checksum, and parses it in a resource-bounded child process. The final transaction publishes text, structure and source coordinates together with the terminal job state. [Ingestion lifecycle, coordinates, and parser configuration](ingestion.md)

Each parse publication creates durable work for both default chunking strategies. Chunk workers read the same canonical parsed snapshot, produce text with source segments, and commit each complete chunk set independently. PostgreSQL cascades obsolete sets when a replacement parse commits. The embedding worker consumes complete BGE-native chunk sets, validates model input, and commits workspace-scoped vectors atomically. [Embedding architecture and storage](embeddings.md) [Chunking and configuration](chunking.md)

## Semantic retrieval and generation

The API embeds each question using the pinned local BGE profile. The retrieval repository constrains eligible vectors by workspace, active document version and configuration before ranking. Private conversations store question and run state, and citation references resolve through the selected version. The API sends only the current question and selected evidence to Gemini. Use the bearer-authenticated same-origin proxy for SSE. [Retrieval](retrieval.md) · [Generation](generation.md)

## Planned retrieval and grounding

1. Resolve workspace permissions and narrow the query to the authorized collection and document versions.
2. Run keyword and semantic retrieval over that scope, fuse the rankings using Reciprocal Rank Fusion, and rerank a bounded candidate set with a cross-encoder.
3. Assemble evidence from passages with stable identifiers and locations. Preserve competing evidence during comparison.
4. Generate claims tied to cited passages and verify claim-level support against that evidence. Abstain explicitly when evidence is insufficient.
5. Return provenance that can drive PDF highlighting, and capture stage timings and retrieval diagnostics under an explicit telemetry policy.

## Decisions and trade-offs

- A shared Python application keeps configuration and domain rules in one place. The separate worker process allows background jobs and API traffic to use different concurrency limits.
- SQLAlchemy and Alembic make schema changes explicit. pgvector colocates future relational filters and vector access, which simplifies consistency and tenant scoping. Workload measurements will guide index and scaling choices.
- S3-compatible storage keeps source bytes separate from searchable metadata and supports local MinIO and hosted S3 through the same client interface.
- The development topology uses one Redis instance and separate logical databases. Redis persistence is disabled locally, so a restart can discard queued tasks and results. Durability and access control requirements will determine production topology.
- The local stack uses loopback ports and a pinned MinIO community source build. This increases first-build time and gives developers a reproducible local S3 implementation.
