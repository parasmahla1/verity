# Local cross-encoder reranking

Verity uses `BAAI/bge-reranker-base` at revision `2cfc18c9415c912f9d8155881c133215df768a70`. The MIT-licensed model uses an XLM-RoBERTa sequence classifier with one output logit and a native tokenizer limited to 512 tokens per query-passage pair. The implementation uses the CPU runtime already pinned for embedding, verifies SHA-256 and expected sizes of the local tokenizer, configuration, and Safetensors weights, and loads the built-in architecture without remote code. [Pinned upstream model](https://huggingface.co/BAAI/bge-reranker-base/tree/2cfc18c9415c912f9d8155881c133215df768a70) · [Upstream pair scoring](https://github.com/FlagOpen/FlagEmbedding/blob/master/examples/inference/reranker/README.md)

## Install and verify

```bash
make setup-reranker-model
make dev
make migrate
```

The optional setup command downloads about 1.13 GB into the existing model volume. The API mounts that volume read-only. For native development, install the locked embedding extra, then run the model installer from `backend`. `RERANKER_MODEL_CACHE_DIR` overrides the ignored `backend/.reranker` directory.

```bash
cd backend
uv sync --locked --extra embedding
uv run --locked --extra embedding python -m app.reranking.assets
VERITY_REAL_RERANKER=1 uv run --locked --extra embedding pytest tests/test_hybrid.py -m real_reranker -s
```

Ordinary tests use a controlled scorer. Run the optional Docling layout test in a separate process before or after real BGE tests. Each loads a model and their combined CPU and memory use can affect timing. The first reranked request loads the cross-encoder lazily. Other profiles work without these assets.

## Pair token budget

The reranker tokenizes the question and original passage with its native tokenizer. Each pair counts four special tokens in the XLM-RoBERTa layout. If one pair is too long, the remaining sequence budget sets the passage window length. Consecutive windows overlap by 32 tokens, capped at half the window length for narrow budgets. All passage tokens are covered. A request that exceeds the candidate, window, or total pair limit fails explicitly. Every window uses the same query. A chunk retains its original text and provenance for citations and context.

The scorer batches valid pairs, checks that it received one finite logit per pair, and uses the largest logit for each chunk. Max-window scoring can favor chunks with more windows. Logits order candidates by question relevance. Fusion rank and chunk UUID break ties. The trace records the longest native pair for each candidate, the number of windows, total pairs, raw logit, final rank, and whether the full passage was evaluated.

## Capacity

Each API process runs one reranking call at a time and keeps the model loaded in memory. `RERANKER_MAX_CONCURRENT_REQUESTS` bounds admitted work, including queued calls, and defaults to one. The timeout starts at admission. A disconnect or timeout cancels pending batches. An already running inference batch can finish before the slot becomes available again. Default limits are four pairs per batch, 30 candidates, eight windows per candidate, 80 total pairs, and a 90-second timeout. CPU thread count is shared with embedding through `EMBEDDING_CPU_THREADS`. The embedding worker remains a separate process. CPU time, memory, and latency vary with candidate depth, pair lengths, and the number of API processes. [Hybrid profiles](hybrid-retrieval.md) · [Evaluation](../evaluation/README.md)
