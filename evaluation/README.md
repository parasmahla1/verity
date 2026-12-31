# Verity evaluation plan

Verity will measure whether retrieval finds supporting evidence and whether the final response accurately uses it. Experiments will use versioned document collections and annotated questions, with authorization scope, relevant passage IDs, acceptable claims, and expected abstention where applicable.

## Planned experiments

| Experiment | Compare |
| --- | --- |
| Chunking | Fixed-size baseline versus structure-aware chunks with equivalent document scope |
| Retrieval | Keyword-only, semantic-only, and hybrid retrieval with Reciprocal Rank Fusion |
| Reranking | Fused candidates before and after cross-encoder reranking at fixed candidate depths |
| Grounding | Responses with and without claim-level verification and an abstention threshold |
| Cross-document comparison | Coverage of contributing and conflicting sources across document versions |

## Planned metrics

- Retrieval quality will use Recall@k, MRR, and nDCG@k on labeled passages.
- Attribution will measure citation precision, citation coverage, and passage location accuracy.
- Grounding will track the supported and contradicted claim rates.
- Abstention will measure precision and recall on answerable and unanswerable queries and the relationship between answer coverage and unsupported claims.
- Operational metrics will include per-stage latency, end-to-end p50 and p95 latency, and failures by stage.

Keep a held-out split isolated from tuning and pin document versions, model versions, index settings, and random seeds where applicable. Report dataset size, annotation assumptions, candidate depth, and the run configuration alongside metrics. Track slice-level performance for exact keywords, paraphrases, multiple sources, contradictions, and insufficient evidence.

## Reproduce a chunking comparison

Generate a self-authored two-page PDF from the repository root.

```bash
uv run --project backend --locked python evaluation/chunking_fixture.py /tmp/verity-chunking-fixture.pdf
```

Upload that PDF to a test workspace and wait for parsing. Use the workspace ID and document ID to compare both strategies against the same active parsed representation.

```bash
docker compose exec -T backend python -m app.services.chunking.inspect \
  --workspace-id WORKSPACE_UUID --document-id DOCUMENT_UUID --compare --format json
```

The report records the parser library version, representation ID and version, source hash, strategy and tokenizer configuration fingerprints, token counts, source mapping quality, source coverage, overlap, and timing. Use the same representation and configuration for repeat runs. Runtime varies by machine. [Chunking methods and settings](../docs/chunking.md)

## Reproduce an embedding performance comparison

Use the synthetic PDF above and wait for its two BGE-native chunk sets. Run the benchmark in the worker image after installing the model.

```bash
docker compose exec -T embedding-worker python -m app.services.embeddings.benchmark \
  --workspace-id WORKSPACE_UUID --document-id DOCUMENT_UUID --batch-size 1 --batch-size 8
```

The report includes the pinned profile, native chunk configurations, device and library versions, model loading, token validation, inference time, throughput and cache hits. Each batch size starts with an empty in-process cache and immediately repeats the same inputs with that cache populated. Later runs can use the already-loaded model. Persisted indexing metrics on the API record real database cache hits and insertion time. Neither experiment measures retrieval relevance.

## Run the synthetic retrieval benchmark

Generate the three self-authored PDFs and upload them to one test workspace. Index both native strategies. The corpus has 28 answerable questions and four unanswerable questions, with manually specified gold anchors in the canonical parsed elements.

```bash
PYTHONPATH=backend uv run --project backend --locked --extra embedding \
  python evaluation/retrieval_benchmark.py --write-corpus /tmp/verity-retrieval-corpus

PYTHONPATH=backend uv run --project backend --locked --extra embedding \
  python evaluation/retrieval_benchmark.py --workspace-id WORKSPACE_UUID \
  --doc water WATER_UUID --doc forest FOREST_UUID --doc coastal COASTAL_UUID
```

Use one pinned parser and the same text corpus for all modes. A chunk matches a gold passage when its primary segments cover at least half of that passage's canonical code-point interval. Repeated overlap does not earn credit again. Recall counts discovered gold passages. Precision uses the requested K as its denominator and grants gain only for a newly discovered passage. MRR uses the first matching rank and nDCG uses binary novel-evidence gain. Unanswerable items contribute to latency and ANN agreement but are excluded from relevance metrics. HNSW agreement is overlap with the exact Top-K for the same strategy. The report records exact fallback counts as well as agreement.

For a disposable integration run with actual BGE, use the isolated database settings from the embedding guide and run `VERITY_REAL_EMBEDDING=1 uv run --project backend --locked --extra embedding pytest backend/tests/integration/test_retrieval.py -m real_embedding`. Set `VERITY_RETRIEVAL_REPORT` to write the benchmark JSON.
