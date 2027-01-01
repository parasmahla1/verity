# Claim-level grounding verification

In Research, open **Search options** and select **Evidence verification**. The API accepts
`verification_mode: "strict"` on questions. **Standard** uses `"disabled"`, the
citation-validated baseline. The server sets the default through `GROUNDING_VERIFICATION_MODE`
and can disable strict requests with `GROUNDING_ALLOW_STRICT=false`. Historical answers appear
as **Not independently verified**.

```bash
make setup-verifier-model
make migrate
docker compose up -d backend
```

For native development, install the assets from the backend directory. Set
`NLI_MODEL_CACHE_DIR` in the process environment to use a different cache directory.

```bash
cd backend
uv run --locked --extra embedding python -m app.verification.assets
cd ..
make verify-nli
```

## Checkpoint and input

Verity uses the Apache 2.0 English `cross-encoder/nli-MiniLM2-L6-H768` checkpoint at
`b95119ce93d3e065de6214e38cd4a97b0f2f2c6d`. The six-layer RoBERTa sequence classifier
was trained on SNLI and MultiNLI. The pinned SafeTensors file is about 313 MiB, versus about
541 MiB for the evaluated DeBERTa-small alternative's weights. MiniLM fits the existing
PyTorch 2.16.0 and Transformers 5.27.1 CPU runtime. Verity validates the pinned config and
tokenizer files and checks the mapping **0 contradiction, 1 entailment, 2 neutral**. The
installer verifies file sizes and hashes and populates a persistent cache. The API loads the
model lazily, using local files and the built-in RoBERTa class. [Pinned checkpoint](https://huggingface.co/cross-encoder/nli-MiniLM2-L6-H768/tree/b95119ce93d3e065de6214e38cd4a97b0f2f2c6d) · [DeBERTa comparison](https://huggingface.co/cross-encoder/nli-deberta-v3-small)

The source excerpt is the premise and the claim is the hypothesis. The native byte-level
BPE tokenizer constructs `<s> premise </s></s> hypothesis </s>` within 512 tokens. The
premise uses overlapping windows where needed, with up to 48 tokens of overlap. Each
window records half-open character offsets in its canonical chunk, the exact
premise-token range, the total native input-token count, and scores. A two-passage premise uses a double
newline between sources and must fit intact. If any selected full passage exceeds its window budget, the affected claim
is omitted. The trace marks partial coverage. If the total inference budget is exhausted,
strict mode publishes a verification-unavailable response.

## Claim and decision pipeline

1. Gemini receives the authorised evidence context and the `verity-atomic-claims-v1` JSON schema. It proposes atomic text, evidence IDs, and optional verbatim quotes. The schema contains no standalone prose, model verification labels, or free-form limitations. Gemini receives a
   simplified array grammar. Pydantic applies all claim, citation, and text limits locally.
   [Gemini schema limitations](https://aistudio.google.com/docs/structured-output#simplifying-complex-schemas)
2. The API assigns `C1`, `C2` and subsequent identifiers and removes exact duplicates. It rejects unusable or over-budget claims, obvious compound clauses, invalid references, and fabricated or ambiguous quotations. The compound check is conservative and heuristic.
3. The verifier considers cited excerpts first and fills remaining slots from the authorised generation context in retrieval order. It assesses the surrounding passage before upgrading a supporting quote to an exact citation. A shorter quote gets an independent NLI assessment. Evidence supported elsewhere in a chunk receives a broad citation unless an independently assessed exact quote is available.
4. The decision policy combines three-label softmax outputs, decision margins, coverage, and deterministic checks. The default entailment threshold is **0.95**, the contradiction threshold is **0.90**, and both margins are **0.50**. A margin measures the distance to the strongest other label. These operating points were chosen using 24 development examples and frozen before evaluating the 40 held-out examples.
5. The backend formats verified claims and their citations itself. Supported source-attributed excerpts can explain a discrepancy when competing passages contain directly attributable quantities in the same text template. Other discrepancies stay unresolved with references for inspection. Unsupported draft text is confined to the explicitly labelled technical panel.

The numerical check handles signed decimal values, ISO dates, percentages, some decimal
fractions, and common duration, mass, and distance units. Strong quantitative contradiction
requires matching wording and a single differing comparable value, which protects against
conflating different voltage, time, or dataset settings. Different dimensions block numerical
support. Two passages can substantiate a narrow comparison when both state the same supported
metric and evaluation scope, the values are comparable, and the complete joint premise fits
and does not trigger the model contradiction veto.
A wide range of quantitative paraphrases, implicit comparisons, ties, and arbitrary
multi-document synthesis remain outside these rules.

Retrieval relevance determines what the system considers. Citation localisation determines
where to find that text. Grounding assesses whether the examined excerpts support a claim.
Classifier scores are uncalibrated. NLI can confuse related entities, time frames, or evaluation
conditions, including when it signals a conflict. Contradiction checks cover the assessed
excerpts in the selected context. The system does not search the workspace for every
possible counterexample. [Abstention policy](abstention.md) · [Evaluation](../evaluation/README.md)

## Publication and access

The API performs inference outside database transactions. It rechecks workspace access, the
conversation owner, the run state, and source versions in the existing publication transaction.
Migration `0010_grounding` adds one strict verification record per committed assistant answer,
scoped to its workspace, run, and message through composite foreign keys. The retrieval run records the selected mode. The strict record stores the
frozen policy fingerprint, configuration, claim outcomes, source-relative evidence offsets,
scores, timing, and categorical rule reasons. Document text stays in canonical chunks.
Source replacement or deletion invalidates dependent runs and cascades from their removed
assistant messages. Conversation deletion cascades from its retrieval runs.

Strict SSE adds `verification_started`, `claims_prepared`, `evidence_assessment_started` when
there are claims to assess, `verification_completed`, and `final_answer_prepared`. Those events
include progress and counts. `response_completed` carries the committed message and citations.

The authenticated run owner can inspect
`GET /api/v1/workspaces/{workspace_id}/retrieval-runs/{run_id}/verification` and use
`/verification/evidence/{evidence_id}` on the same run to locate an assessed source.
A historical standard answer has no independent assessment trace. The Research claim
panel uses these protected routes and the existing PDF viewer. Raw claims, excerpts,
requests, and credentials stay out of operational logs.

## Resource controls

By default strict mode assesses up to six claims, six selected evidence passages per claim,
three windows per passage, and 96 NLI windows per request. Independent quotation checks and
the optional combined premise count against the same 96-window budget. Batches contain up
to four windows. One single-threaded inference executor owns the model per API process and
uses the shared `EMBEDDING_CPU_THREADS` intra-operation budget, two by default. Requests
beyond the configured admission cap fail closed. The 60-second default deadline includes
waiting for the executor and model initialization. CPU operations already in progress finish
their current batch after cancellation. The model is reused, and parsing and embedding
workers do not initialize it.

Normal CI uses deterministic generation and NLI fixtures. Real inference and the paired PDF
benchmark are opt-in. [Environment settings](../.env.example) · [Reproduction commands](../evaluation/README.md)
