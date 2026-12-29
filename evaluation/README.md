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

This directory currently contains the evaluation design. Datasets, experiment code, and measured results will follow as the pipeline is implemented.
