# Grounding verification benchmark

dev split, 24 self-authored, manually annotated examples.
Model `cross-encoder/nli-MiniLM2-L6-H768`, revision `b95119ce93d3e065de6214e38cd4a97b0f2f2c6d`.
Dataset fingerprint `c65c9b9612f55a0c39db80b2eae8a4eb31fc474b39badda6eb7bad645cb49351`.

| Metric | NLI argmax across evaluated windows | Strict policy |
| --- | ---: | ---: |
| Accuracy | 0.66667 | 0.875 |
| Macro F1 | 0.74031 | 0.90558 |
| Supported precision | 0.83333 | 1.0 |
| Supported retention | 0.625 | 0.75 |
| Contradiction recall | 1.0 | 1.0 |
| Fraction accepted | 0.25 | 0.25 |
| Unsupported rejection | 0.9375 | 1.0 |

The strict policy accepted 6 claims, including
0 unsupported claims. Cold initialisation took 19859.53 ms.
Warm end-to-end verification p50/p95 were 53.2 /
69.21 ms. Warm NLI p50/p95 were 52.55 /
68.26 ms.

| Category | Examples | Strict accuracy |
| --- | ---: | ---: |
| conflict | 1 | 1.0 |
| date | 1 | 1.0 |
| difficult_negative | 2 | 1.0 |
| entity | 1 | 1.0 |
| multi | 2 | 1.0 |
| negation | 3 | 1.0 |
| negative_number | 1 | 1.0 |
| numeric | 4 | 1.0 |
| paraphrase | 3 | 1.0 |
| partial | 1 | 1.0 |
| percent_decimal | 1 | 0.0 |
| scope | 2 | 0.5 |
| units | 2 | 0.5 |

Policy disagreements with independent gold labels

- D07 (units) expected supported, received insufficient.
- D18 (percent_decimal) expected supported, received insufficient.
- D19 (scope) expected insufficient, received contradicted.

The synthetic examples test specified distinctions in supplied text. The benchmark does not
estimate production factual reliability, and label scores are uncalibrated.
