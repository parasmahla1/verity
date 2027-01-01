# Hybrid retrieval

The default Research profile is semantic search with fixed-size chunks, exact cosine ranking, and Top-8. **Search options** exposes four profiles.

| Profile | Candidate pipeline |
| --- | --- |
| Semantic search | BGE and exact cosine or HNSW, followed by Top-K |
| Keyword search | PostgreSQL full-text search, followed by Top-K |
| Hybrid search | Semantic and keyword candidates, reciprocal rank fusion, then Top-K |
| Hybrid + reranking | The same fused pool, followed by local cross-encoder reranking and Top-K |

```mermaid
flowchart TD
  Question[Question and workspace scope] --> Check[Authorize and check eligible documents]
  Check --> Embed[Embed question if using vectors]
  Embed --> Snapshot[Read one PostgreSQL snapshot]
  Snapshot --> Vector[Semantic candidates]
  Snapshot --> Keyword[Keyword candidates]
  Vector --> Fusion[Reciprocal rank fusion]
  Keyword --> Fusion
  Fusion --> Rerank[Optional local cross-encoder]
  Rerank --> Final[Select final Top-K]
  Vector --> Final
  Keyword --> Final
  Final --> Evidence[Budget and deduplicate evidence]
  Evidence --> Answer[Generate, validate citations, and persist]
```

## Keyword matching

Migration `0008_hybrid` creates a stored `tsvector` on `document_chunks` and GIN index `ix_document_chunks_search_vector`. PostgreSQL computes the value for existing and newly inserted chunks. The index build and stored-column rewrite can lock the table and require additional disk space, so plan a migration window for large collections. A downgrade to the prior schema requires resolving any stored keyword-only candidates, because the former schema requires a cosine distance.

The generated vector uses NFKC normalization and `pg_catalog.english`. For each question, the versioned `nfkc-english-or-v1` query policy normalizes text, derives unique PostgreSQL lexemes, sorts them by the C collation, and takes up to 32. PostgreSQL quotes each retained term, and the service joins the terms with OR. Questions and the constructed query enter SQL as parameters. Empty or stopword-only questions produce zero keyword candidates. Matching candidates are ranked by `ts_rank_cd` with normalization 0, breaking ties by chunk UUID.

English stemming and stopwords can obscure multilingual terms and exact identifiers. PostgreSQL can tokenize a hyphenated term into several lexemes and handle punctuation and decimal strings differently from a literal search. Treat technical terms, acronyms, product names, and numeric matches as search signals. GIN supports the matching predicate. Depending on selectivity and the size of the eligible corpus, PostgreSQL can choose a different plan. [PostgreSQL full-text functions](https://www.postgresql.org/docs/17/functions-textsearch.html)

## Corpus and execution

Both branches use the same workspace ID, selected-document scope, active parsed representation, completed native chunk configuration, and complete BGE embedding set. Keyword search avoids running an embedding model for the query and still uses the aligned corpus. In hybrid mode the branches run sequentially in one repeatable-read transaction. Both branches finish before model reranking begins, so no transaction stays open during local scoring or generation. A later authorization and source-version check precedes returning search results or publishing a conversation answer.

The initial hybrid pools allow up to 30 semantic and 30 lexical candidates, retain up to 20 after fusion, and return Top-8. Deployment settings bound the candidate sizes and smoothing constant. Clients can select only the published profiles, chunking strategies, vector algorithms and bounded Top-K. `RETRIEVAL_DEFAULT_STRATEGY` still selects the chunking strategy. `RETRIEVAL_DEFAULT_PROFILE` selects the retrieval profile. Semantic fingerprints retain their original values. Hybrid fingerprints record the lexical policy, pool limits, RRF constant and applicable reranker model and input policy.

RRF adds `1 / (k + rank)` for each list in which a chunk appears, using one-based ranks and smoothing constant 60 by default. It combines by chunk UUID and uses UUID ascending to break ties. Cosine similarity and lexical scores remain separate. Content and source overlap are evaluated later during context construction, so identical text from two documents can contribute distinct candidates.

## Traces and errors

Conversation traces record the requested and executed profile, the actual vector algorithm, pool counts and overlap, ranking changes, evidence exclusions, and measured timings. Historical semantic traces retain their rank and cosine score. Stages that never ran have no scores or timings. Source replacement or deletion invalidates runs that referenced the obsolete candidate records. Failed database operations and unavailable cross-encoder assets end the request with sanitized feedback. An empty keyword result is a completed lexical branch. Existing HNSW-to-exact fallbacks remain visible and preserve the selected retrieval profile. [Research API](retrieval.md) · [Generation and SSE](generation.md) · [Ablation methodology](../evaluation/README.md)
