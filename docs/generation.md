# Evidence-grounded generation

Add `GEMINI_API_KEY` to the ignored root `.env` and restart the backend. The key is server-only. The default model is `gemini-3.5-flash-lite` and can be changed by the server operator with `GEMINI_MODEL`. Older sampling parameters are deprecated for the default model. The provider uses a fixed versioned instruction, structured JSON output, a bounded output size and at most the configured number of retries inside the request timeout. [Default model limits](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite) · [Structured outputs](https://aistudio.google.com/docs/structured-output)

The current question and selected excerpts are sent to Gemini. Verity excludes conversation history, credentials, unrelated workspace data and storage references. Review the applicable Gemini account terms for how submitted data is handled. Keep the key unset to use document management and local retrieval without generation. An empty eligible corpus returns insufficient evidence without invoking the provider. [Gemini API terms](https://aistudio.google.com/docs/terms)

## Evidence and citations

The version 3 prompt can return a verbatim quotation for a cited excerpt. Verity validates the quote against the stored chunk, persists its offsets when unambiguous, and resolves PDF highlights from the original parsed spans. [Quotation validation and precision](citations.md)

The selected search profile supplies the final ranked passages. Verity removes exact duplicates and suppresses candidates that repeat at least 85% of their primary source offsets within the same version. It budgets complete passages in rank order using a conservative estimate of one token per UTF-8 byte, plus prompt instructions, schema, envelope and output reserve. This estimate differs from Gemini's tokenizer. Provider-reported usage is recorded separately. The trace includes passages excluded by the fusion pool, final Top-K, overlap, duplication, or budget. [Hybrid retrieval](hybrid-retrieval.md)

The prompt supplies question and passage data in a JSON envelope separate from system instructions. Passage content is untrusted and the model has no tools. The backend assigns evidence IDs for each run and derives the citation list from inline references such as `[E1]` or `[E1, E2]`. Repeated references share one citation entry. Each inline reference must identify an excerpt in the supplied context. The backend resolves document names, pages, and excerpts from the persisted source mapping. Citation validation checks the existence and scope of the references. Prompt injection and unsupported claims remain limitations of this baseline.

Conversation history records model-reported `answered`, `partially_answered`, or `insufficient_evidence` outcomes. The server substitutes a fixed abstention message for an insufficient result and uses fixed feedback for malformed, incomplete or uncited answers. Previous answers are excluded from evidence and follow-up resolution. Ask self-contained questions.

## Streaming

The question endpoint uses authenticated POST and unbuffered server-sent events. It emits `request_started`, `retrieval_started`, `retrieval_completed`, `context_prepared`, and `generation_started` as stages happen. `response_completed` contains the committed answer and citations, or `request_failed` contains a sanitized error. A duplicate idempotency key returns `request_replayed` with existing status. SSE comments keep idle connections open while model work runs. The interface receives execution progress and a complete validated answer. Raw provider JSON and intermediate model tokens stay server-side.

Keyword and hybrid profiles add `lexical_retrieval_completed` when the lexical branch runs. Hybrid profiles can also emit `semantic_retrieval_completed` and `rank_fusion_completed`. The reranked profile adds `reranking_started` and `reranking_completed` when the fused pool contains passages. A reranker failure ends the request with a sanitized error and leaves its conversation entry available for inspection.

The question commits before generation. Database transactions close during inference and external calls. Each conversation allows one active question and replays duplicate requests without another provider call. The server cancels work when the stream disconnects and expires interrupted runs when the conversation is next read or used. Source changes and membership are checked again before publication. The browser displays model text as escaped paragraphs with limited emphasis and keeps cited excerpts as plain text.

## Verify

Run `make setup-embedding-model`, `make dev` and `make migrate`. From a local workspace with indexed test documents, open **Research**. Use synthetic documents for a live provider check. The automated integration suite uses a controlled provider while also supporting real local BGE through its optional test marker. With a configured key, submit a question whose answer appears explicitly in a synthetic document. Check its committed citations, trace model version, finish reason and provider token usage.

## Strict structured draft

Strict mode uses the versioned `verity-atomic-claims-v1` schema. The provider proposes standalone
claims, evidence IDs, and optional exact quotations. The service assesses each well-formed claim
locally and constructs the published answer from that result. It emits verification progress
before the committed terminal event. [Draft schema, SSE and final publication](grounding-verification.md)
