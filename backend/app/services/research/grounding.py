from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from json import dumps
from time import perf_counter
from typing import Literal

from app.core.config import Settings
from app.services.research.citations import quote_offsets
from app.services.research.drafts import DRAFT_VERSION, Claim, Draft, prepare
from app.services.research.generation import Answer, Context, PassageQuote, insufficient, validate
from app.services.research.retrieval import Source
from app.verification.assets import LABELS, MODEL, REVISION, SEQUENCE_LIMIT
from app.verification.consistency import clauses, combined_comparison, compare
from app.verification.model import OVERLAP, Assessment, Limits, Pair, Provider, Window

ClaimStatus = Literal[
    "supported", "contradicted", "insufficient", "conflicting", "verification_error"
]
Outcome = Literal[
    "supported",
    "partially_supported",
    "conflicting_evidence",
    "insufficient_evidence",
    "verification_unavailable",
]
ABSTENTION = "The retrieved evidence did not establish an answer to this question."


def elapsed(start: float) -> float:
    return round((perf_counter() - start) * 1000, 2)


@dataclass(frozen=True)
class Policy:
    entailment: float
    contradiction: float
    entailment_margin: float
    contradiction_margin: float
    max_claims: int
    max_evidence: int
    limits: Limits
    cpu_threads: int

    @classmethod
    def from_settings(cls, settings: Settings):
        return cls(
            settings.nli_entailment_threshold,
            settings.nli_contradiction_threshold,
            settings.nli_entailment_margin,
            settings.nli_contradiction_margin,
            settings.grounding_max_claims,
            settings.grounding_max_evidence_per_claim,
            Limits(
                settings.nli_batch_size,
                settings.nli_max_windows_per_evidence,
                settings.nli_max_total_pairs,
            ),
            settings.embedding_cpu_threads,
        )

    def record(self) -> dict:
        return {
            "model": MODEL,
            "revision": REVISION,
            "labels": list(LABELS.values()),
            "sequence_limit": SEQUENCE_LIMIT,
            "window_overlap_tokens": OVERLAP,
            "input_policy": "roberta-premise-hypothesis-v1",
            "draft_schema": DRAFT_VERSION,
            "association_policy": "cited-then-context-one-bounded-comparison-v1",
            "decision_policy": "complete-window-margin-and-quantity-v1",
            "consistency_policy": "same-template-decimal-units-comparison-v1",
            "publication_policy": "approved-claims-and-attributed-excerpts-v1",
            **asdict(self),
        }

    def qualifies(self, window: Window, label: str) -> bool:
        score = window.scores[label]
        margin = score - max(value for key, value in window.scores.items() if key != label)
        threshold, required = (
            (self.entailment, self.entailment_margin)
            if label == "entailment"
            else (self.contradiction, self.contradiction_margin)
        )
        return score >= threshold and margin >= required


@dataclass
class Decision:
    claim: Claim
    status: ClaimStatus = "insufficient"
    supporting: dict[str, str | None] = field(default_factory=dict)
    contradicting: dict[str, str | None] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    assessments: list[dict] = field(default_factory=list)
    consistency_ms: float = 0

    def record(self) -> dict:
        return {
            "id": self.claim.id,
            "text": self.claim.text,
            "status": self.status,
            "supporting_evidence_ids": list(self.supporting),
            "contradicting_evidence_ids": list(self.contradicting),
            "reasons": list(dict.fromkeys(self.reasons)),
            "assessments": self.assessments,
        }


@dataclass(frozen=True)
class Grounded:
    answer: Answer
    outcome: Outcome
    claims: list[Decision]
    configuration: dict
    timings: dict[str, float]
    duration_ms: float
    error: str | None = None

    def summary(self) -> dict:
        totals = Counter(claim.status for claim in self.claims)
        return {
            "mode": "strict",
            "status": self.outcome,
            "configuration_hash": sha256(
                dumps(self.configuration, sort_keys=True).encode()
            ).hexdigest(),
            "claim_count": len(self.claims),
            "supported_count": totals["supported"],
            "unsupported_count": len(self.claims) - totals["supported"],
            "conflicting_count": totals["conflicting"],
            "contradicted_count": totals["contradicted"],
            "insufficient_count": totals["insufficient"],
            "error_count": totals["verification_error"],
            "duration_ms": self.duration_ms,
        }

    def record(self) -> dict:
        return {
            "summary": self.summary(),
            "configuration": self.configuration,
            "timings": self.timings,
            "error": self.error,
            "claims": [claim.record() for claim in self.claims],
        }


def available(context: Context) -> dict[str, Source]:
    return {item.evidence_id: item.source for item in context.selections if item.evidence_id}


def associate(claim: Claim, sources: dict[str, Source], maximum: int) -> list[Pair]:
    identities = list(dict.fromkeys([*claim.evidence_ids, *sources]))[:maximum]
    pairs = [Pair((identity,), (sources[identity].text,), claim.text) for identity in identities]
    # Only combine two cited passages with independently parsed, matching metric and scope.
    if len(claim.evidence_ids) == 2 and set(claim.evidence_ids) <= set(identities):
        premises = tuple(sources[identity].text for identity in claim.evidence_ids)
        if combined_comparison(claim.text, premises):
            pairs.append(Pair(claim.evidence_ids, premises, claim.text))
    for identity, quote in claim.quotes.items():
        span = quote_offsets(sources[identity].text, quote)
        if identity in identities and span and quote.strip() != sources[identity].text.strip():
            pairs.append(Pair((identity,), (quote,), claim.text, quotation_start=span[0]))
    return pairs


def exact_evidence(source: str, quote: str | None, start: int, end: int) -> str | None:
    if quote and quote.strip() == source[start:end].strip() and quote_offsets(source, quote):
        return quote
    return None


def decide(
    claim: Claim, assessments: list[Assessment], sources: dict[str, Source], policy: Policy
) -> Decision:
    result = Decision(claim)
    if claim.rejection:
        result.reasons.append(claim.rejection)
        return result
    if len(claim.evidence_ids) > policy.max_evidence:
        result.reasons.append("cited_evidence_budget")
        return result
    if len(sources) > policy.max_evidence:
        result.reasons.append("context_passage_limit")
    incomplete = False
    matched: dict[str, str] = {}
    alternative: dict[str, str] = {}
    supported_quotes: dict[str, str] = {}
    for item in assessments:
        identities = item.pair.evidence_ids
        joint = len(identities) > 1
        quote_start = item.pair.quotation_start
        details = []
        incomplete |= not item.complete and not joint and quote_start is None
        for window in item.windows:
            spans = (
                tuple(
                    (start + quote_start, end + quote_start) for start, end in window.source_spans
                )
                if quote_start is not None
                else window.source_spans
            )
            passages = tuple(
                sources[identity].text[start:end]
                for identity, (start, end) in zip(identities, spans, strict=True)
            )
            rules = []
            if joint:
                started = perf_counter()
                rule = combined_comparison(claim.text, passages)
                result.consistency_ms += (perf_counter() - started) * 1000
                if rule and not policy.qualifies(window, "contradiction"):
                    result.supporting.update(dict.fromkeys(identities))
                    rules.append(rule)
            else:
                identity = identities[0]
                original = sources[identity].text
                started = perf_counter()
                complete_clauses = set(clauses(original))
                findings = [
                    (rule, clause)
                    for rule, clause in compare(claim.text, passages[0])
                    if clause is None or clause in complete_clauses
                ]
                result.consistency_ms += (perf_counter() - started) * 1000
                entailment = policy.qualifies(window, "entailment")
                for rule, clause in findings:
                    if entailment and rule in {"not_quantitative", "quantities_match"}:
                        quote = exact_evidence(original, claim.quotes.get(identity), *spans[0])
                        if quote_start is None:
                            if identity not in result.supporting or quote:
                                result.supporting[identity] = quote
                            if rule == "quantities_match" and clause:
                                matched[identity] = clause
                        elif item.complete and quote:
                            supported_quotes[identity] = quote
                    if quote_start is None:
                        if rule == "same_scope_quantity_mismatch" and clause:
                            result.contradicting[identity] = None
                            alternative[identity] = clause
                        elif rule == "not_quantitative" and policy.qualifies(
                            window, "contradiction"
                        ):
                            result.contradicting[identity] = None
                    rules.append(rule)
            result.reasons.extend(rule for rule in rules if rule != "not_quantitative")
            details.append(
                {
                    "source_spans": spans,
                    "input_tokens": window.tokens,
                    "premise_token_span": window.premise_token_span,
                    "scores": window.scores,
                    "label": window.label,
                    "consistency": rules,
                }
            )
        result.assessments.append(
            {
                "evidence_ids": identities,
                "complete": item.complete,
                "quotation_only": quote_start is not None,
                "window_count": len(details),
                "windows": details,
            }
        )
    for identity in result.supporting.keys() & supported_quotes.keys():
        result.supporting[identity] = supported_quotes[identity]
    if incomplete:
        result.reasons.append("incomplete_window_coverage")
        result.supporting.clear()
        result.status = "insufficient"
    elif result.supporting and result.contradicting:
        result.status = "conflicting"
        # A verbatim, same-template report is independently attributable to its source.
        # Other conflicts retain both trace references but never publish guessed alternatives.
        if matched and alternative and not (matched.keys() & alternative.keys()):
            result.supporting = matched
            result.contradicting = alternative
            result.reasons.append("attributable_same_scope_reports")
        else:
            result.reasons.append("unresolved_discrepancy")
    elif result.contradicting:
        result.status = "contradicted"
        result.reasons.append("contradiction_signal")
    elif result.supporting:
        result.status = "supported"
        result.reasons.append("within_support_policy")
    else:
        result.reasons.append("no_complete_support")
    return result


def construct(
    decisions: list[Decision], context: Context, draft_status: str
) -> tuple[Answer, Outcome]:
    lines = []
    quotes: dict[str, set[str | None]] = {}
    evidence = available(context)
    discrepancy = any(item.status == "conflicting" for item in decisions)

    for item in decisions:
        if item.status == "supported":
            citations = ", ".join(item.supporting)
            lines.append(f"{item.claim.text} [{citations}]")
            for identity, quote in item.supporting.items():
                quotes.setdefault(identity, set()).add(quote)
        elif "attributable_same_scope_reports" in item.reasons:
            examples = [
                next(iter(item.supporting.items())),
                next(iter(item.contradicting.items())),
            ]
            for identity, quote in examples:
                if quote is None:
                    continue
                name = evidence[identity].document_name
                # Citation markers are server-owned. Names and excerpts remain plain text.
                safe_name = " ".join(name.split()).replace("[", "(").replace("]", ")")[:100]
                safe_quote = " ".join(quote.split()).replace("[", "(").replace("]", ")")
                lines.append(f"{safe_name} reports “{safe_quote}” [{identity}]")
                quotes.setdefault(identity, set()).add(quote)
    if not lines and not discrepancy:
        return insufficient(ABSTENTION), "insufficient_evidence"
    if discrepancy:
        outcome = "conflicting_evidence"
        lines.append("The assessed excerpts contain an unresolved discrepancy.")
        if not quotes:
            # Keep navigable broad references without reasserting disputed claims.
            for item in decisions:
                if item.status == "conflicting":
                    for identity in dict.fromkeys([*item.supporting, *item.contradicting]):
                        quotes.setdefault(identity, set()).add(None)
            lines[-1] += f" [{', '.join(sorted(quotes))}]"
    elif draft_status == "partially_answered" or any(
        item.status != "supported" for item in decisions
    ):
        outcome = "partially_supported"
        lines.append(
            "Some requested information could not be established from the assessed excerpts."
        )
    else:
        outcome = "supported"
    exact = [
        PassageQuote(evidence_id=identity, quote=quote)
        for identity, options in quotes.items()
        if len(options) == 1
        and (quote := next(iter(options))) is not None
        and quote_offsets(evidence[identity].text, quote)
    ]
    return validate(
        Answer(
            status="answered" if outcome == "supported" else "partially_answered",
            answer="\n\n".join(dict.fromkeys(lines)),
            evidence_ids=list(quotes),
            citations=exact,
            limitations=[],
        ),
        context,
    ), outcome


def unavailable(
    policy: Policy, start: float, reason: str, claims: tuple[Claim, ...] | list[Claim] = ()
) -> Grounded:
    return Grounded(
        insufficient("Evidence verification is unavailable. Retry or explicitly select Standard."),
        "verification_unavailable",
        [Decision(claim, "verification_error", reasons=[reason]) for claim in claims],
        policy.record(),
        {},
        elapsed(start),
        reason,
    )


def assess(
    claims: list[Claim],
    context: Context,
    draft_status: str,
    policy: Policy,
    provider: Provider,
    cancelled: Callable[[], bool] = lambda: False,
    prepared_ms: float = 0,
) -> Grounded:
    start = perf_counter()
    source = available(context)
    groups = [
        associate(claim, source, policy.max_evidence)
        if not claim.rejection and len(claim.evidence_ids) <= policy.max_evidence
        else []
        for claim in claims
    ]
    association_ms = elapsed(start)
    pairs = [pair for group in groups for pair in group]
    predictions = provider.predict(pairs, policy.limits, cancelled)
    if [item.pair for item in predictions.assessments] != pairs:
        raise ValueError("NLI results do not match the requested pairs.")
    policy_start = perf_counter()
    offset = 0
    decisions = []
    windows = 0
    for claim, group in zip(claims, groups, strict=True):
        rows = predictions.assessments[offset : offset + len(group)]
        offset += len(group)
        for row in rows:
            if (row.complete and not row.windows) or len(row.windows) > policy.limits.windows:
                raise ValueError("Invalid NLI window coverage.")
            for window in row.windows:
                window.validate()
                if len(window.source_spans) != len(row.pair.premises) or any(
                    not 0 <= left < right <= len(passage)
                    for (left, right), passage in zip(
                        window.source_spans, row.pair.premises, strict=True
                    )
                ):
                    raise ValueError("Invalid NLI window offsets.")
            windows += len(row.windows)
        decisions.append(decide(claim, rows, source, policy))
    if windows > policy.limits.pairs:
        raise ValueError("Invalid NLI pair count.")
    decision_ms = elapsed(policy_start)
    consistency_ms = round(sum(item.consistency_ms for item in decisions), 2)
    finish = perf_counter()
    answer, outcome = construct(decisions, context, draft_status)
    return Grounded(
        answer,
        outcome,
        decisions,
        policy.record(),
        {
            "claim_preparation_ms": prepared_ms,
            "association_ms": association_ms,
            "model_load_ms": predictions.model_load_ms,
            "inference_ms": predictions.inference_ms,
            "consistency_ms": consistency_ms,
            "policy_ms": round(max(0, decision_ms - consistency_ms), 2),
            "construction_ms": elapsed(finish),
            "premise_pairs": len(pairs),
            "evaluated_windows": windows,
        },
        round(elapsed(start) + prepared_ms, 2),
    )


def assess_draft(draft: Draft, context: Context, policy: Policy, provider: Provider) -> Grounded:
    start = perf_counter()
    claims = prepare(draft, context, policy.max_claims)
    return assess(claims, context, draft.status, policy, provider, prepared_ms=elapsed(start))
