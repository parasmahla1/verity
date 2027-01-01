"""Measure local NLI and the strict claim policy against independently annotated examples."""

import argparse
import csv
import json
import resource
from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter
from uuid import UUID

from app.services.research.drafts import Draft, DraftClaim
from app.services.research.generation import build_context
from app.services.research.grounding import Policy, assess_draft
from app.services.research.retrieval import Source
from app.verification.assets import model_directory
from app.verification.model import Limits, LocalNLI

DATA = Path(__file__).with_name("grounding_cases.tsv")
LABELS = ("supported", "contradicted", "insufficient", "conflicting")
GRID = ((0.75, 0.75, 0.20), (0.85, 0.85, 0.30), (0.90, 0.90, 0.40), (0.95, 0.90, 0.50))


@dataclass(frozen=True)
class Example:
    id: str
    split: str
    category: str
    label: str
    claim: str
    passages: tuple[str, ...]
    supporting: tuple[int, ...]
    contradicting: tuple[int, ...]
    annotation: str


def examples():
    def references(value):
        return () if value == "-" else tuple(map(int, value.split(",")))

    with DATA.open(encoding="utf-8", newline="") as stream:
        return [
            Example(
                row["id"],
                row["split"],
                row["category"],
                row["label"],
                row["claim"],
                tuple(row["passages"].split(" || ")),
                references(row["support"]),
                references(row["contradiction"]),
                row["annotation"],
            )
            for row in csv.DictReader(stream, delimiter="\t")
        ]


def fixture_source(passage, rank):
    return Source(
        UUID(int=rank),
        UUID(int=rank + 1000),
        f"Report {rank}.pdf",
        UUID(int=rank + 2000),
        UUID(int=rank + 3000),
        "pymupdf",
        "2.3",
        passage,
        len(passage.split()),
        1,
        1,
        [],
        [],
        "page_only",
        None,
        rank,
    )


def ratio(numerator, denominator):
    return round(numerator / denominator, 5) if denominator else None


def quality(rows, field, labels=LABELS):
    matrix = {label: dict.fromkeys(labels, 0) for label in labels}
    for row in rows:
        matrix[row["gold"]][row[field]] += 1
    classification = {}
    for label in labels:
        hit = matrix[label][label]
        positives = sum(line[label] for line in matrix.values())
        actual = sum(matrix[label].values())
        classification[label] = {
            "tp": hit,
            "predicted": positives,
            "gold": actual,
            "precision": ratio(hit, positives),
            "recall": ratio(hit, actual),
            "f1": ratio(2 * hit, positives + actual),
        }
    count = len(rows)
    accepted = sum(row[field] == "supported" for row in rows)
    retained = matrix["supported"]["supported"]
    total_supported = sum(matrix["supported"].values())
    return {
        "count": count,
        "accuracy": ratio(sum(matrix[label][label] for label in labels), count),
        "macro_f1": ratio(
            sum(item["f1"] or 0 for item in classification.values()), len(labels)
        ),
        "per_class": classification,
        "confusion": matrix,
        "accepted_count": accepted,
        "accepted_fraction": ratio(accepted, count),
        "supported_retained": retained,
        "supported_retention": ratio(retained, total_supported),
        "unsupported_accepted": accepted - retained,
        "unsupported_rejected": count - total_supported - accepted + retained,
        "unsupported_rejection": ratio(
            count - total_supported - accepted + retained, count - total_supported
        ),
    }


def distribution(values):
    return {
        "count": len(values),
        "p50": round(median(values), 2) if values else None,
        "p95": round(quantiles(values, n=100, method="inclusive")[94], 2)
        if len(values) >= 10
        else None,
    }


class CachedPredictions:
    def __init__(self, model):
        self.model = model
        self.results = {}

    def predict(self, pairs, limits, cancelled):
        key = tuple(pairs), limits
        if key not in self.results:
            self.results[key] = self.model.predict(pairs, limits, cancelled)
        return self.results[key]


def evaluate(cases, policy, provider):
    rows = []
    for case in cases:
        sources = [
            fixture_source(part, index) for index, part in enumerate(case.passages, 1)
        ]
        context = build_context("Assess the claim.", sources, 15000, 768, strict=True)
        draft = Draft(
            status="answered",
            claims=[
                DraftClaim(text=case.claim, evidence_ids=sorted(context.evidence_ids))
            ],
        )
        start = perf_counter()
        result = assess_draft(draft, context, policy, provider)
        decision = result.claims[0]
        labels = {
            item["label"] for pair in decision.assessments for item in pair["windows"]
        }
        raw = (
            "conflicting"
            if {"entailment", "contradiction"} <= labels
            else "supported"
            if "entailment" in labels
            else "contradicted"
            if "contradiction" in labels
            else "insufficient"
        )
        rows.append(
            {
                "id": case.id,
                "gold": case.label,
                "raw": raw,
                "policy": decision.status,
                "category": case.category,
                "reasons": decision.reasons,
                "gold_support": list(case.supporting),
                "gold_contradiction": list(case.contradicting),
                "support": list(decision.supporting),
                "contradiction": list(decision.contradicting),
                "timings_ms": result.timings
                | {"total": round((perf_counter() - start) * 1000, 2)},
            }
        )
    return rows


def markdown(report):
    model = report["configuration"]
    measured = report["policy"]
    nli = report["raw_nli"]
    latency = report["latency_ms"]
    cold = report["cold_model_ms"]
    return (
        f"""# Grounding verification benchmark

{report["split"]} split, {measured["count"]} self-authored, manually annotated examples.
Model `{model["model"]}`, revision `{model["revision"]}`.
Dataset fingerprint `{report["dataset_sha256"]}`.

| Metric | NLI argmax across evaluated windows | Strict policy |
| --- | ---: | ---: |
| Accuracy | {nli["accuracy"]} | {measured["accuracy"]} |
| Macro F1 | {nli["macro_f1"]} | {measured["macro_f1"]} |
| Supported precision | {nli["per_class"]["supported"]["precision"]} | {measured["per_class"]["supported"]["precision"]} |
| Supported retention | {nli["supported_retention"]} | {measured["supported_retention"]} |
| Contradiction recall | {nli["per_class"]["contradicted"]["recall"]} | {measured["per_class"]["contradicted"]["recall"]} |
| Fraction accepted | {nli["accepted_fraction"]} | {measured["accepted_fraction"]} |
| Unsupported rejection | {nli["unsupported_rejection"]} | {measured["unsupported_rejection"]} |

The strict policy accepted {measured["accepted_count"]} claims, including
{measured["unsupported_accepted"]} unsupported claims. Cold initialisation took {cold} ms.
Warm end-to-end verification p50/p95 were {latency["total"]["p50"]} /
{latency["total"]["p95"]} ms. Warm NLI p50/p95 were {latency["inference_ms"]["p50"]} /
{latency["inference_ms"]["p95"]} ms.

| Category | Examples | Strict accuracy |
| --- | ---: | ---: |
"""
        + "".join(
            f"| {name} | {values['count']} | {values['accuracy']} |\n"
            for name, values in report["categories"].items()
        )
        + "\nPolicy disagreements with independent gold labels\n\n"
        + "".join(
            f"- {row['id']} ({row['category']}) expected {row['gold']}, received {row['policy']}.\n"
            for row in report["rows"]
            if row["gold"] != row["policy"]
        )
        + """
The synthetic examples test specified distinctions in supplied text. The benchmark does not
estimate production factual reliability, and label scores are uncalibrated.
"""
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("split", choices=("dev", "heldout"))
    cli.add_argument("--freeze", type=Path, required=True)
    cli.add_argument("--json", type=Path, required=True)
    cli.add_argument("--markdown", type=Path)
    args = cli.parse_args()
    dataset_hash = sha256(DATA.read_bytes()).hexdigest()
    cases = [case for case in examples() if case.split == args.split]
    model = LocalNLI(model_directory(), 2)
    policy = Policy(0.85, 0.85, 0.30, 0.30, 6, 6, Limits(), 2)
    candidates = []
    if args.split == "dev":
        cached = CachedPredictions(model)
        for entailment, contradiction, margin in GRID:
            candidate = replace(
                policy,
                entailment=entailment,
                contradiction=contradiction,
                entailment_margin=margin,
                contradiction_margin=margin,
            )
            scored = quality(evaluate(cases, candidate, cached), "policy")
            candidates.append((candidate, scored))
        policy, _ = max(
            candidates,
            key=lambda item: (
                -item[1]["unsupported_accepted"],
                item[1]["macro_f1"],
                item[1]["supported_retention"],
                item[0].entailment,
            ),
        )
        args.freeze.write_text(
            json.dumps(
                {
                    "dataset_sha256": dataset_hash,
                    "configuration": policy.record(),
                },
                indent=2,
            )
            + "\n"
        )
    else:
        frozen = json.loads(args.freeze.read_text())
        if dataset_hash != frozen["dataset_sha256"]:
            raise ValueError("The frozen policy refers to another dataset.")
        configuration = frozen["configuration"]
        policy = replace(
            policy,
            **{
                key: configuration[key]
                for key in (
                    "entailment",
                    "contradiction",
                    "entailment_margin",
                    "contradiction_margin",
                )
            },
        )
        if policy.record() != configuration:
            raise ValueError("The frozen model or verification policy has changed.")
    load_start = perf_counter()
    _ = model.tokenizer, model.model
    cold = (perf_counter() - load_start) * 1000
    if args.split == "dev":
        # The development grid has already loaded the assets. Its first inference measured cold.
        cold = next(iter(cached.results.values())).model_load_ms
    rows = evaluate(cases, policy, model)
    report = {
        "split": args.split,
        "dataset_sha256": dataset_hash,
        "configuration": policy.record(),
        "development_candidates": [
            {"configuration": p.record(), "metrics": q} for p, q in candidates
        ],
        "cold_model_ms": round(cold, 2),
        "peak_rss_mib_linux": round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2
        ),
        "latency_ms": {
            field: distribution([row["timings_ms"][field] for row in rows])
            for field in (
                "claim_preparation_ms",
                "association_ms",
                "inference_ms",
                "consistency_ms",
                "policy_ms",
                "construction_ms",
                "total",
            )
        },
        "window_count": sum(row["timings_ms"]["evaluated_windows"] for row in rows),
        "pair_count": sum(row["timings_ms"]["premise_pairs"] for row in rows),
        "raw_nli": quality(rows, "raw"),
        "policy": quality(rows, "policy"),
        "categories": {
            name: quality([row for row in rows if row["category"] == name], "policy")
            for name in sorted(Counter(case.category for case in cases))
        },
        "rows": rows,
    }
    args.json.write_text(json.dumps(report, indent=2) + "\n")
    rendered = markdown(report)
    if args.markdown:
        args.markdown.write_text(rendered)
    print(rendered)


if __name__ == "__main__":
    main()
