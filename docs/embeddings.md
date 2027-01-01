# Local embeddings and vector indexing

A completed BGE-compatible chunk set queues an embedding set in the same PostgreSQL transaction. The existing dispatcher publishes its ID to Celery after commit. The dedicated `embedding-worker` consumes the `embeddings` queue. It loads chunk text from PostgreSQL and runs local CPU inference. Parsing, chunking and diagnostic work use the `celery` queue. The embedding worker retains a loaded model within each child process.

## Model and input limits

Verity uses the MIT-licensed `BAAI/bge-small-en-v1.5` at revision `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`. The BERT configuration has a hidden size of 384 and supports 512 positions. The native WordPiece tokenizer adds `[CLS]` and `[SEP]`; both count toward the limit. The provider pools the first token, L2-normalizes to float32, and rejects wrong dimensions, non-finite values, and zero norms. Documents use their exact chunk text. The internal query method applies BGE's retrieval query instruction. [Pinned model card and files](https://huggingface.co/BAAI/bge-small-en-v1.5/tree/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a)

The runtime uses Transformers 5.27.1, PyTorch 2.16.0, Tokenizers 0.23.3, and safetensors 0.8.0. Only the pinned BERT configuration, tokenizer and safetensors are loaded. Model code ships with Transformers. Inference disables gradients and uses evaluation mode. The worker checks native token counts against the stored chunk and rejects sequences longer than 512 before model execution. Truncation is disabled.

Previous `cl100k_base` chunk sets remain available under their existing fingerprints. The additional BGE-native fixed-size and structure-aware configurations have the same default maximum of **480 total tokens**, including the two special tokens. They use the same overlap policy and vector profile. WordPiece may normalize characters or classify a word as unknown for inference. Verity keeps the canonical source text and offsets for inspection.

## Setup

```bash
make setup-embedding-model
make dev
make migrate
```

The setup step downloads and verifies the pinned public files in a persistent Docker volume mounted read-only by the worker. The weight file is 133.5 MB and the tokenizer is 0.7 MB. Docker builds and `make install` provision only the small tokenizer for parsing workers and tests. The full worker has a 2 GiB container limit, one process and two CPU threads by default. A single 11-token inference in the worker image measured about 459 MiB peak process RSS, including runtime and model initialization. Larger batches require more memory. Missing or invalid assets produce a recoverable terminal state that operators can requeue after setup. Set `EMBEDDING_ENABLED=false` to pause new embedding work and native chunk scheduling.

For native development, install `uv sync --project backend --locked --extra embedding`. From `backend`, run `uv run --locked --extra embedding python -m app.embedding.assets` and start a worker with `celery -A app.workers.celery_app:celery_app worker -Q embeddings --concurrency=1` in that environment. `EMBEDDING_MODEL_CACHE_DIR` overrides the default ignored `backend/.embedding` directory.

| Setting | Default |
| --- | ---: |
| `EMBEDDING_CHUNK_TOKENS` | 480 |
| `EMBEDDING_BATCH_SIZE` | 16 |
| `EMBEDDING_BATCH_TOKENS` | 8192 padded tokens |
| `EMBEDDING_MAX_CHUNKS` | 5000 |
| `EMBEDDING_TIMEOUT_SECONDS` | 300 soft, 310 hard |
| `EMBEDDING_LEASE_SECONDS` | 360 |
| `EMBEDDING_MAX_ATTEMPTS` | 3 |
| `EMBEDDING_RETRY_BASE_SECONDS` | 10 |
| `EMBEDDING_WORKER_CONCURRENCY` | 1 |
| `EMBEDDING_CPU_THREADS` | 2 |

Batches preserve chunk order. Batch limits apply to padded model input. Queue prefetch is one, late acknowledgements support redelivery, and hard task limits bound each worker attempt.

## Persistence, cache and recovery

Migration `0006_embeddings` adds immutable profiles, durable embedding sets, and vectors linked to the matching source chunks. A profile fingerprint covers the model and tokenizer revision, inference runtime, dimensions, pooling, normalization and formatting. The database permits one embedding set for a chunk set and profile, with one vector per chunk. Publication validates all rows, checks the execution lease, and commits all vectors and their counts together.

Cache lookup uses the workspace ID, profile identity and SHA-256 of the exact model input. Completed vectors serve as the persistent cache. Duplicate inputs inside one operation also reuse a computed vector. Parallel operations can perform the same inference before either commits. If deletion or a replacement parse removes the last copy of a vector, that cache entry disappears. A previous parse stays available until a replacement succeeds. Deletion conflicts with active claims, cancels pending work, and cascades to vectors. The dispatcher recovers expired attempts and applies bounded retries for temporary failures.

```bash
docker compose exec -T ingestion-dispatcher python -m app.services.ingestion.dispatch --enqueue-embeddings --limit 25
docker compose exec -T ingestion-dispatcher python -m app.services.ingestion.dispatch --enqueue-embeddings --retry-failed --limit 25
docker compose exec -T ingestion-dispatcher python -m app.services.ingestion.dispatch
```

Backfill queues missing default BGE chunk sets and compatible embeddings without rewriting existing configurations. The same command uses the server-selected settings, so changes to the native token budget create distinct chunk sets. The retry flag also requeues failed work. A direct dispatcher run checks completed counts for consistency and attempts delivery and lease recovery.

## Index and inspection

The column is pgvector `vector(384)`. Migration creates a cosine HNSW index with `m=16` and `ef_construction=64`, plus relational indexes for tenancy, chunk lineage, and profile-scoped cache lookups. A future model with different dimensions needs a separate compatible layout or migration. Semantic retrieval resolves authorized workspace, selected documents, current parse, chunk configuration, completed embedding set and compatible profile before using vectors. Relational filters can reduce the candidate coverage of an approximate index. [Exact and HNSW retrieval](retrieval.md)

The document's **Processing details** panel shows indexing per strategy. A document is indexed when both selected compatible configurations for its active parsed snapshot have committed every vector. Indexing completion indicates that vectors are stored and does not measure retrieval or answer quality.

| Workspace-scoped endpoint | Purpose |
| --- | --- |
| `GET /indexing` | Current parsed snapshot, per-strategy status and timing, expected and completed counts |
| `GET /embedding-sets` | Paginated metadata for embedding sets on the active parse |
| `POST /indexing/reprocess` | Queue missing or failed selected configurations for an owner or editor |

The routes sit under `/api/v1/workspaces/{workspace_id}/documents/{document_id}`. Responses omit raw vectors and private runtime details. Viewers can inspect metadata, and controls poll while chunking or embedding is active.

## Verification and measurements

Hybrid search uses the same embedding revision and completed chunk-set eligibility rules as semantic search. The local cross-encoder has its own weights and native query-passage input budget. Both models use `EMBEDDING_CPU_THREADS` in the API process. [Hybrid retrieval](hybrid-retrieval.md) · [Local reranking](reranking.md)

Ordinary CI provisions the native tokenizer and uses a deterministic fake provider for infrastructure tests. The separately marked BGE integration test uses real PostgreSQL, Redis, MinIO and Celery. It verifies norms, vector lineage, scoped cache reuse, and the cosine ordering of related and unrelated example passages.

```bash
VERITY_REAL_EMBEDDING=1 uv run --project backend --locked --extra embedding \
  pytest backend -m real_embedding -s
```

Set the isolated database, broker and MinIO variables described in the document guide. The benchmarking CLI measures fresh and warm in-process caches for both native chunk sets and different batch sizes. It reports tokenizer, configuration, runtime and timing metadata without returning document text or vectors. [Embedding experiment](../evaluation/README.md)
