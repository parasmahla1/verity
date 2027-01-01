# Document chunking

Passage citations translate half-open chunk offsets through primary segments to canonical parsed text. Generated separators and contextual headings cannot establish exact locations. [Citation localisation](citations.md)

Each successful parse transaction creates both baseline chunk sets for the new parsed snapshot. When indexing is enabled, the transaction also queues the two BGE-native configurations. [Embedding-compatible chunks](embeddings.md) The dispatcher sends the set IDs to Celery after commit. The worker reads canonical parsed elements from PostgreSQL in reading order. The original PDF stays in its private bucket. The chunker runs locally without contacting a model provider.

## Strategies and token budgets

Both baseline strategies use the pinned `cl100k_base` vocabulary and `tiktoken` 0.12.0. The tokenizer verifies the vocabulary SHA-256 at load time and caches the encoding per process. Docker builds and `make install` provision the vocabulary. Native development can install it explicitly with `cd backend && uv run --locked python -m app.chunking.tokenizer --install`. Later embedding models need their own input-limit validation. These experimental defaults are a starting point for comparisons. [Upstream encoding definition](https://github.com/openai/tiktoken/blob/0.12.0/tiktoken_ext/openai_public.py)

- **Fixed-size** builds one stream from the ordered source elements with blank-line separators. It chooses token windows across elements, pages, and sections. Each window is recounted after adjusting its boundaries to valid Unicode code points.
- **Structure-aware** keeps consecutive elements with the same parser-supplied section path together. It groups short paragraphs and lists, cuts at section changes, and preserves standalone structured tables. Long blocks use token windows with a preference for sentence or line boundaries. Overlap uses whole elements when they fit, or a bounded suffix within long blocks. No overlap crosses a section change. The optional heading prefix uses a source-backed heading from the same section and is off by default.
- **Tables** use row boundaries when the parser’s ordered cells reconstruct the canonical table text exactly. Whole tables are preferred, and longer tables repeat earlier column-header rows when those rows fit alongside evidence. An oversized row uses bounded text windows. Row references link back to the canonical table, including its cells and spans. Captions and available table boxes remain associated with the table. Incomplete structure uses traceable text.

Every emitted chunk is measured with its separators and any repeated context. The implementation leaves the source text unchanged. To bound work on exceptionally long runs, token candidate cuts are prepared in 4,096-code-point blocks and the final chunk is capped at 8,192 code points. This can underfill the token target on highly compressible text. The fixed-size strategy can cross arbitrary formatting boundaries. Structure-aware output depends on parser labels and can cross pages when the observed section path stays the same. PyMuPDF typically supplies text geometry and reading order without section labels. Docling can supply more layout information.

| Setting | Default | Meaning |
| --- | --- | --- |
| `CHUNK_TARGET_TOKENS` | 480 | Target size |
| `CHUNK_MAX_TOKENS` | 480 | Hard token limit on the emitted chunk |
| `CHUNK_OVERLAP_TOKENS` | 64 | Requested maximum overlap |
| `CHUNK_MIN_PREFERRED_TOKENS` | 64 | Preferred minimum, used for packing and short-chunk statistics |
| `CHUNK_INCLUDE_HEADING_CONTEXT` | false | Include source-backed heading prefixes when they fit in structure-aware chunks |
| `CHUNK_MAX_COUNT` | 5,000 | Per-set chunk limit |
| `CHUNK_MAX_INPUT_CHARACTERS` | 500,000 | Accepted source code points per parsed snapshot |
| `CHUNK_PROCESS_TIMEOUT_SECONDS` | 45 | Celery soft limit, with a hard limit ten seconds later |
| `CHUNK_MAX_ATTEMPTS` | 3 | Attempts per queued set |
| `CHUNK_RETRY_BASE_SECONDS` | 10 | Initial retry delay before jitter |
| `CHUNK_EXECUTION_LEASE_SECONDS` | 90 | Ownership expires after this interval |

Configuration requires `overlap < target <= maximum` and `preferred minimum <= target`. The execution lease exceeds the hard time limit. The worker also caps serialized output at 32 MiB per set. A limit failure leaves other completed sets available.

## Source mappings and identity

Offsets are half-open Unicode code-point indexes in the exact stored element and chunk strings. JavaScript consumers need to convert to UTF-16 indexes before slicing with JavaScript string methods. Source segments identify their canonical parsed element by the pair of the parsed snapshot ID and its one-based reading order. Segment roles distinguish primary evidence, repeated context, and generated separators. Generated separators have no element offsets or geometry.

Page numbers start at one. Bounding boxes stay in unrotated, crop-relative PDF points with a top-left origin. When a chunk contains only part of the text covered by a box, the box is retained with an approximate mapping. Coordinates are omitted where the parser supplied none. The chunk and each source segment expose their mapping quality. [Ingestion coordinates and parser behavior](ingestion.md)

A canonical JSON configuration fingerprint includes the strategy version, tokenizer identity and vocabulary hash, budgets, and text-preservation version. Chunk set IDs derive from that fingerprint and the parsed snapshot UUID. Chunk IDs also include the ordinal and SHA-256 of emitted text. Repeated occurrences therefore have separate IDs. A new parsed snapshot produces new IDs.

## Lifecycle and retention

Migration `0005_chunking` adds `chunk_sets` and `document_chunks`. Chunk sets are unique per parsed snapshot and configuration, and a composite foreign key enforces the workspace/document/snapshot association. Chunks have unique ordinals within their set. Both strategies can complete independently.

Sets move from pending to processing and then completed, retry wait, or failed. The dispatcher retries deliveries after reservations expire and recovers expired execution leases. Temporary failures use bounded exponential backoff with jitter. Claims and final publication share the document lock with parsing and deletion. The transaction publishes all rows and summary counts together, after checking the current claim and lease.

Until a replacement parse commits, its predecessor remains the active snapshot with its chunks. Successful replacement cascades to the old sets and chunks. Delayed work for deleted sets is skipped. Deletion conflicts while a chunk worker holds a processing claim, and invalidates pending or retrying work before deleting the original. Once storage deletion succeeds, associated rows cascade.

Run the backfill repeatedly to queue missing default sets for existing parses. Each run selects at most `--limit` documents. Running the dispatcher with no flags performs one recovery and dispatch cycle.

```bash
docker compose exec -T ingestion-dispatcher python -m app.services.ingestion.dispatch --enqueue-chunks --limit 25
docker compose exec -T ingestion-dispatcher python -m app.services.ingestion.dispatch
```

## Inspect and compare

Open **Processing details** on a workspace document to see parse status and the two default chunk strategies. A completed set can be inspected by page. Owners and editors can retry failed or missing default sets. Viewers can inspect chunks in workspaces they can access.

The following endpoints are under `/api/v1/workspaces/{workspace_id}/documents/{document_id}`.

| Method and path | Purpose |
| --- | --- |
| `GET /chunking` | Active parsed snapshot and both default statuses, metrics, and sanitized failures |
| `GET /chunk-sets` | Paginated configurations on the active snapshot |
| `GET /chunk-sets/{chunk_set_id}/chunks` | Paginated completed chunks, text, and source mappings |
| `POST /chunking/reprocess` | HTTP 202 for an idempotent request to queue missing or failed default sets |

Chunk endpoints require workspace access and use private, no-store responses. List endpoints accept `page` and `page_size` up to 25 rows per response. Chunk text is rendered as text in the browser. Chunk completion represents preparation for future embedding and retrieval.

For a reproducible comparison on one active snapshot, run the internal CLI with the workspace and document IDs. JSON reports include parser library and representation versions, the source hash, configuration fingerprints, token and overlap distributions, source coverage, and measured runtime. They omit document text. Timing varies by run.

```bash
docker compose exec -T backend python -m app.services.chunking.inspect \
  --workspace-id WORKSPACE_UUID --document-id DOCUMENT_UUID --compare --format json
```

Configuration flags allow budget and heading-context experiments without changing persisted sets. The comparison describes chunking and provenance characteristics. Retrieval accuracy requires a retrieval pipeline and labeled queries. [Fixture and comparison](../evaluation/README.md)

## Verify

Run `make install` before host tests, or use the Compose environment. The integration workflow uses a self-authored research PDF, an isolated PostgreSQL database and MinIO bucket, Redis, and a real Celery worker. Use `make smoke` to verify the development services. See the database and storage test variables in the document guide and set `VERITY_TEST_REDIS_URL` for the real broker workflow. [Integration setup](documents.md)
