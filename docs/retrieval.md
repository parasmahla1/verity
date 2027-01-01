# Research retrieval

Research uses the same pinned local BGE embedding profile as document indexing. Queries use the profile's query instruction and native tokenizer, including special tokens. Oversized questions are rejected before inference. A single bounded executor lazily loads and reuses the model in each API process. The first query includes model loading. `RETRIEVAL_EMBEDDING_TIMEOUT_SECONDS` defaults to 45 seconds, and the executor keeps its slot until timed-out work actually stops. [Embedding configuration](embeddings.md)

## Eligibility and ranking

Every search verifies current workspace membership. Eligible vectors belong to uploaded documents, their active parsed representations, the selected complete native chunk sets, and complete embedding sets for the configured BGE profile. Explicitly selected document IDs must all be present in the workspace and indexed for the chosen strategy. Missing or inaccessible IDs receive the same response. Workspace-wide results report eligible and excluded document counts.

The default is Top-8 exact cosine retrieval over fixed-size native chunks. Users may select structure-aware chunks, HNSW, or a bounded Top-K. The server resolves the strategy to its native configuration fingerprint and pins the embedding profile. Each run persists a fingerprint of its effective retrieval configuration.

Exact retrieval materializes every eligible distance before sorting by distance and chunk ID. HNSW uses pgvector's cosine index and transaction-local `ef_search` and strict iterative scans. The query checks the PostgreSQL plan for actual HNSW use. If the planner chose another path or the filtered ANN scan returned fewer rows than expected, Verity executes the exact path and records the fallback. HNSW can miss relevant neighbors even when it fills Top-K. Cosine similarity measures embedding proximity. [pgvector iterative scans](https://github.com/pgvector/pgvector/tree/v0.8.2#iterative-index-scans)

## API

All routes require authentication and current workspace membership. The following are relative to `/api/v1/workspaces/{workspace_id}`.

| Route | Behavior |
| --- | --- |
| `POST /search` | Semantic retrieval and provenance without generation |
| `GET /research/documents` | Paginated document choices and strategy-specific indexing state |
| `GET /conversations`, `POST /conversations` | List or create private conversations |
| `GET /conversations/{id}`, `PATCH /conversations/{id}`, `DELETE /conversations/{id}` | Conversation detail, rename and delete |
| `GET /conversations/{id}/messages` | Paginated questions and associated answer or failure states |
| `POST /conversations/{id}/messages` | Save a question and stream real execution stages |
| `GET /retrieval-runs/{id}` | Owner-only retrieval trace |

Search accepts `question`, `scope` (`workspace` or `selected_documents`), `document_ids`, `mode` (`exact` or `approximate`), `strategy` (`fixed` or `structure`), `top_k`, and optional `retrieval_strategy` (`semantic`, `lexical`, `hybrid`, or `hybrid_reranked`). `mode` chooses the vector algorithm. Keyword-only requests omit it. Conversation questions additionally require a client-generated UUID `request_id`. The browser uses a same-origin authenticated proxy and keeps private caches in memory scoped to identity and workspace. Raw vectors are omitted from responses. [Hybrid profiles and configuration](hybrid-retrieval.md)

## Traces and source lifecycle

Migration `0007_research` creates conversations, messages, runs, candidates and citations. Migration `0008_hybrid` adds searchable chunk text and nullable component rankings. Composite foreign keys bind each candidate to the workspace, parsed snapshot, and chunk set used. Traces record branch and final ranks, source inclusion and exclusion, citations, timings, and provider usage when available. Historical semantic ranks and scores remain accessible. Historical evidence is read from the referenced chunk while it exists.

An original parsed version remains eligible until a replacement commits. Successful reprocessing or the start of source deletion invalidates all runs that referenced that source, deletes their generated answers and candidate references, and retains the user's questions and non-content run status. Publication rechecks workspace access and source eligibility after generation. Workspace deletion cascades conversations once existing document cleanup rules are met. [Authorization](authorization.md)

## Benchmark

The baseline evaluation compares both native strategies in exact and HNSW modes using one pinned BGE revision, one parser configuration, one corpus and a hand-authored set of questions. Source matches come from canonical parsed offsets. The benchmark runs without Gemini. Its scores describe the synthetic fixture and do not establish production retrieval quality. [Benchmark commands and methodology](../evaluation/README.md)

## Grounding after retrieval

The API can use the output of any retrieval profile for strict claim verification. The verifier
reads only authorised passages from the generation context and leaves their ranking intact.
It records semantic support separately from similarity, keyword ranks, RRF, and cross-encoder
relevance. [Grounding and evidence association](grounding-verification.md)
