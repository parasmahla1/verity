# Grounding verification benchmark

heldout split, 40 self-authored, manually annotated examples.
Model `cross-encoder/nli-MiniLM2-L6-H768`, revision `b95119ce93d3e065de6214e38cd4a97b0f2f2c6d`.
Dataset fingerprint `c65c9b9612f55a0c39db80b2eae8a4eb31fc474b39badda6eb7bad645cb49351`.

| Metric | NLI argmax across evaluated windows | Strict policy |
| --- | ---: | ---: |
| Accuracy | 0.575 | 0.75 |
| Macro F1 | 0.60584 | 0.7745 |
| Supported precision | 0.77778 | 1.0 |
| Supported retention | 0.5 | 0.64286 |
| Contradiction recall | 0.875 | 0.875 |
| Fraction accepted | 0.225 | 0.225 |
| Unsupported rejection | 0.92308 | 1.0 |

The strict policy accepted 9 claims, including
0 unsupported claims. Cold initialisation took 18467.79 ms.
Warm end-to-end verification p50/p95 were 74.54 /
111.1 ms. Warm NLI p50/p95 were 73.62 /
109.82 ms.

| Category | Examples | Strict accuracy |
| --- | ---: | ---: |
| ambiguity | 1 | 0.0 |
| comparison | 1 | 1.0 |
| conflict | 4 | 1.0 |
| date | 1 | 1.0 |
| difficult_negative | 3 | 1.0 |
| distraction | 1 | 0.0 |
| entity | 1 | 0.0 |
| metric | 1 | 1.0 |
| multi | 4 | 0.75 |
| negation | 3 | 1.0 |
| negative_number | 2 | 1.0 |
| numeric | 4 | 1.0 |
| paraphrase | 4 | 0.75 |
| partial | 2 | 0.5 |
| percent_decimal | 1 | 0.0 |
| scope | 3 | 0.66667 |
| units | 4 | 0.5 |

Policy disagreements with independent gold labels

- H07 (units) expected supported, received insufficient.
- H10 (entity) expected insufficient, received contradicted.
- H18 (percent_decimal) expected supported, received insufficient.
- H19 (scope) expected insufficient, received contradicted.
- H20 (paraphrase) expected supported, received insufficient.
- H27 (multi) expected contradicted, received insufficient.
- H29 (distraction) expected supported, received conflicting.
- H34 (units) expected supported, received insufficient.
- H37 (ambiguity) expected insufficient, received contradicted.
- H40 (partial) expected insufficient, received contradicted.

The synthetic examples test specified distinctions in supplied text. The benchmark does not
estimate production factual reliability, and label scores are uncalibrated.
