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

## Run the expanded hybrid ablation

The original 32-question semantic benchmark remains the regression fixture. The expanded fixture has six self-authored reports arranged in near-duplicate pairs and 54 questions, including 14 development and 40 held-out questions. The annotations give a question ID, category, expected answer, answerability, and stable report, section and passage labels. The runner resolves those labels to the active representation's canonical parsed offsets. The documents include similar IDs, abbreviations, reversed digits, conflicting procedures, irrelevant notes and questions requiring evidence from multiple reports.

Generate the PDFs from the repository root. Upload them to one dedicated workspace and wait for both native chunking strategies to finish indexing.

```bash
PYTHONPATH=backend uv run --project backend --locked --extra embedding \
  python evaluation/hybrid_benchmark.py --write-corpus /tmp/verity-hybrid-fixture

PYTHONPATH=backend uv run --project backend --locked --extra embedding \
  python evaluation/hybrid_benchmark.py --workspace-id WORKSPACE_UUID \
  --doc aqua-pilot UUID --doc aqua-followup UUID \
  --doc marsh-east UUID --doc marsh-west UUID \
  --doc archive-draft UUID --doc archive-approved UUID \
  --json /tmp/verity-hybrid-report.json --markdown /tmp/verity-hybrid-report.md
```

For a disposable full pipeline run, install both pinned models locally and set the isolated database variables from the [embedding guide](../docs/embeddings.md). This test uploads and processes the corpus itself.

```bash
VERITY_REAL_RERANKER=1 VERITY_HYBRID_REPORT=/tmp/verity-hybrid-report.json \
  uv run --project backend --locked --extra embedding pytest \
  backend/tests/integration/test_hybrid_retrieval.py -k real_hybrid_benchmark -s
```

The runner selects among three parameter sets using development-only nDCG@8, then Recall@8, then the smaller fusion depth. It evaluates semantic fixed chunks (E0), semantic structure-aware chunks (E1), hybrid RRF (E2), hybrid RRF plus BGE reranking (E3), and keyword-only search (L0). All use exact vector search when applicable, the same document versions, and Top-8. E2 and E3 use the same initial fused pool for each question. Candidate IDs and tie-breaks are stable within the persisted snapshot. Reindexing the corpus can assign new IDs to tied chunks.

A hit covers at least half of a gold passage's primary offsets within the same parsed document. Recall is the fraction of distinct gold passages covered. Precision@8 credits each result that discovers at least one new gold passage, divided by eight. MRR uses the first such hit. Binary nDCG discounts novel-hit ranks against a gold-count-based ideal. A chunk can cover several gold passages and still earn only one binary gain. The report also includes exact all-gold coverage, candidate and context recall, and context precision measured over included passages. Non-gold excerpts can still be informative, particularly with sparse annotations. Unanswerable questions contribute timing and pool counts and are excluded from gold-passage metrics.

Each timing comes from the tested local hardware. The runner measures query embedding once per question and attributes its warmed time to each semantic profile. Retrieval timing combines that measurement with actual database, fusion, and applicable reranker wall time. The first cross-encoder load is reported separately. The recorded peak RSS covers the entire benchmark process. Treat the reports as controlled synthetic measurements.

### Observed benchmark results

The original 32-question regression reproduced 1.0000 Recall@8 and 0.1384 Precision@8 for both chunking strategies. Fixed-size MRR and nDCG@8 were 0.9286 and 0.9451. Structure-aware MRR and nDCG@8 were 0.9119 and 0.9295. HNSW reproduced the exact Top-8 sets for both strategies with zero fallbacks.

The first full run used PyMuPDF 2.3, the pinned BGE models, four inference threads, PostgreSQL 17 with pgvector, and an Intel i5-1035G1 host with 7.50 GiB of RAM. Peak process RSS was 1.48 GiB. All three development parameter sets tied at nDCG@8 0.8526 and Recall@8 1.0000. The selection rule chose compact, with 15 semantic and 15 keyword candidates, up to 10 fused candidates, RRF k of 60, and final Top-8. Development hybrid nDCG was 0.8526 without reranking and 0.8385 with reranking.

The held-out split included 36 answerable and four unanswerable questions.

| Profile | Recall@8 | MRR | nDCG@8 | Precision@8 | Warm retrieval p50 / p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| E0 · Semantic fixed | 0.9167 | 0.6422 | 0.6986 | 0.1424 | 49.5 / 124.3 ms |
| E1 · Semantic structure | 0.9444 | 0.6542 | 0.7130 | 0.1458 | 43.1 / 63.2 ms |
| L0 · Keyword structure | 0.9444 | 0.6635 | 0.7280 | 0.1458 | 14.1 / 24.9 ms |
| E2 · Hybrid RRF | 0.9444 | 0.6991 | 0.7443 | 0.1458 | 55.6 / 85.5 ms |
| E3 · Hybrid plus reranking | 1.0000 | 0.8935 | 0.9031 | 0.1528 | 12.07 / 17.94 s |

The fused pool covered all held-out gold passages before the final Top-8 cutoff. Reranking raised Recall@1 from 0.4583 to 0.7083 and recovered the missing evidence by Top-8. The held-out reranker averaged 18.12 native input pairs per question. Its warmed inference p50 and p95 were 12.00 s and 17.79 s. Its first load in the benchmark process took 3.01 s. The benchmark recorded zero failed reranking runs and zero vector fallbacks.

Keep exact semantic search as the application default pending real-corpus results. On this fixture, compact hybrid was the stronger interactive profile for a modest latency increase over semantic structure-aware search. Reranking is useful as an opt-in when source ordering and evidence coverage justify the CPU time. The development ranking regression and the small synthetic corpus limit the conclusions.

## Reproduce citation localisation

From the repository root, generate the synthetic fixtures and run the cross-engine geometry assertions.

```bash
PYTHONPATH=backend uv run --project backend --locked python evaluation/citation_localization.py /tmp/verity-pdf-evaluation
cd apps/web
VERITY_CITATION_FIXTURE=/tmp/verity-pdf-evaluation node --test tests/pdf-geometry.test.mjs
```

The local run passed 12 of 12 precision and page-location cases. Ten quotes matched uniquely, and the absent and ambiguous repeated quotes fell back to the source passage. Four rotated or cropped page fixtures also matched PDF.js text positions at all three zoom levels, for 12 successful projections. A separate synthetic PDF checked equivalent viewport rectangles with a nonzero media box origin. The fixture runner tests source location and records no measure of claim support.

## Claim verification and paired E3/E4 evaluation

[grounding_cases.tsv](grounding_cases.tsv) contains 64 self-authored examples with reviewed
source text, independent expected labels, source IDs, and annotation notes. The 24 development
examples and 40 held-out examples use distinct report subjects. The development runner selects
among four threshold/margin combinations by first minimizing unsupported acceptance, then
maximizing macro F1 and supported retention, with the higher entailment threshold as a final
tie-break. The margins in this grid are below the minimum gap implied by their
corresponding score thresholds, so this experiment did not isolate a margin effect.
[Frozen configuration](grounding_policy.json)

```bash
cd backend
uv run --locked --extra embedding python -m app.verification.assets
PYTHONPATH=. uv run --locked --extra embedding python ../evaluation/grounding_benchmark.py dev \
  --freeze /tmp/verity-grounding-policy.json --json /tmp/verity-grounding-dev.json
PYTHONPATH=. uv run --locked --extra embedding python ../evaluation/grounding_benchmark.py heldout \
  --freeze /tmp/verity-grounding-policy.json --json /tmp/verity-grounding-heldout.json
```

The held-out strict policy achieved **30/40 accuracy**, **0.7745 macro F1**, **9/14 supported
claim retention**, and **26/26 unsupported claim rejection**. Equivalent quantities often
failed to pass the semantic threshold, even when the deterministic unit normalizer recognized
the equivalence. The model also confused two distinct doors and classified an irrelevant
negation as a conflict. [Development report](results/grounding-dev.md) ·
[Held-out report](results/grounding-heldout.md) · [Held-out data](results/grounding-heldout.json)

The paired answer evaluation uploads and parses synthetic PDFs, builds structure-aware
chunks and BGE embeddings, and runs PostgreSQL keyword and vector retrieval, RRF, and the
real BGE reranker. E3 and E4 receive exactly the same retrieved excerpts and hand-authored
structured draft for each of 14 questions. E3 validates citations and publishes the draft
assertions. E4 applies the frozen strict policy before publication. The supplementary
E2 + verification run uses the same documents, questions, draft claims and verifier on the
hybrid pool without reranking.

| Answer metric | E3 | E4 | E2 + verification |
| --- | ---: | ---: | ---: |
| Fully correct responses, including correct abstention | 6/14 | 12/14 | 12/14 |
| Faithful factual assertions | 7/15 | 9/9 | 9/9 |
| Unsupported factual assertions | 8/15 | 0/9 | 0/9 |
| Citation support precision | 8/16 | 10/10 | 10/10 |
| Citation support recall | 8/12 | 10/12 | 10/12 |
| Gold answer coverage, by claim | 7/9 | 7/9 | 7/9 |
| Answer coverage, by question | 14/14 | 8/14 | 8/14 |
| Abstention precision | Undefined | 5/6 | 5/6 |
| Abstention recall | 0/5 | 5/5 | 5/5 |
| Abstention F1 | 0 | 0.9091 | 0.9091 |
| False abstention on answerable questions | 0/9 | 1/9 | 1/9 |
| Partial responses | 0 | 1 | 1 |
| Warm measured response p50/p95 | 0.82 / 1.12 s | 1.12 / 1.45 s | 0.36 / 0.52 s |

There were two correctly attributed quantitative discrepancies and one false conflict on
the separate-door reports. E4 abstained on an answerable equivalent-duration question.
Gold assertions and relevant citations are reviewed independently from verifier outputs.
The small paired evaluation times exclude external generation, HTTP and answer persistence.
Models ran on CPU with two inference threads, inside Docker. The paired process peaked at
1124.9 MiB resident memory as measured by Linux. The measurement includes the three models
and fixtures, and varies with process and page residency. The standalone report measures
cold model initialization separately from warm claim verification. [Paired machine-readable report](results/grounding-ablation.json) ·
[Question annotations](grounding_answers.py) · [Development results](results/grounding-dev.json)

To reproduce the paired test, install the BGE embedding, BGE reranking and MiniLM NLI caches
locally or provide their cache directories in the process environment. Point the test DSN
at a disposable pgvector server. The integration fixture creates and drops its own uniquely
named database.

```bash
mkdir -p /tmp/verity-grounding
VERITY_TEST_DATABASE_URL='postgresql+psycopg://verity_test:local-test-password@127.0.0.1:55432/verity_test' \
VERITY_GROUNDING_ABLATION_REPORT_DIR=/tmp/verity-grounding \
  uv run --project backend --locked --extra embedding pytest \
  backend/tests/integration/test_grounding_ablation.py -m real_nli
```
