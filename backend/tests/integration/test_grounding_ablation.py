"""Optional paired evaluation. This uses the disposable integration database fixture."""

import json
import os
import resource
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from uuid import UUID

import pytest
from sqlalchemy.orm import Session
from test_documents import FakeStorage, api_client, workspace
from test_retrieval import index_document, pdf

from app.embedding.assets import model_directory as embedding_directory
from app.embedding.provider import LocalBGEEmbeddingProvider
from app.reranking.assets import model_directory as reranker_directory
from app.reranking.model import LocalReranker
from app.services.research.drafts import Draft, DraftClaim
from app.services.research.generation import Answer, build_context, insufficient, validate
from app.services.research.grounding import Policy, assess_draft
from app.services.research.hybrid import collect, elapsed, finalize
from app.services.research.inference import QueryEncoder
from app.services.research.reranking import configured_limits
from app.services.research.retrieval import SearchRequest, configure
from app.verification.assets import model_directory as verifier_directory
from app.verification.model import LocalNLI

EVALUATION = Path(
    os.getenv("VERITY_EVALUATION_DIR", Path(__file__).resolve().parents[3] / "evaluation")
)
pytestmark = [pytest.mark.real_nli, pytest.mark.real_reranker, pytest.mark.integration]
DISTRACTORS = ("The team archived the protocol.", "The field notes are available in the archive.")


def make_draft(cases, context):
    by_name = {
        selection.source.document_name: selection.evidence_id
        for selection in context.selections
        if selection.evidence_id
    }
    claims = []
    for case in cases:
        # Single generic citation for an unsupported hypothesis with no annotated support.
        ranks = case.supporting or (1,)
        refs = [
            by_name[f"{case.id}-{rank}.pdf"] for rank in ranks if f"{case.id}-{rank}.pdf" in by_name
        ]
        if refs or context.evidence_ids:
            claims.append(
                DraftClaim(text=case.claim, evidence_ids=refs or [min(context.evidence_ids)])
            )
    return Draft(status="answered" if claims else "insufficient_evidence", claims=claims)


def baseline(draft, context):
    if not draft.claims:
        return insufficient("The retrieved evidence did not establish an answer.")
    return validate(
        Answer(
            status="answered",
            limitations=[],
            answer="\n\n".join(
                f"{item.text} [{', '.join(item.evidence_ids)}]" for item in draft.claims
            ),
            evidence_ids=list(
                dict.fromkeys(ref for item in draft.claims for ref in item.evidence_ids)
            ),
        ),
        context,
    )


def score(question, answer, context, draft, assessed, response_ms):
    identity, _, cases, answerable, partial = question
    cited = {
        selection.evidence_id: selection.source.document_name
        for selection in context.selections
        if selection.evidence_id
    }
    assessed_claims = (
        {decision.claim.text: decision for decision in assessed.claims} if assessed else {}
    )
    by_claim = {item.text: item for item in draft.claims}
    asserted = faithful = good_citations = citations = retained = qualified = 0
    for case in cases:
        item = by_claim.get(case.claim)
        determination = assessed_claims.get(case.claim)
        if not item:
            continue
        allowed = {f"{case.id}-{rank}.pdf" for rank in case.supporting}
        if determination and "attributable_same_scope_reports" in determination.reasons:
            references = [
                next(iter(determination.supporting)),
                next(iter(determination.contradicting)),
            ]
            qualified += case.label == "conflicting"
            asserted += 2
            correct = allowed | {f"{case.id}-{rank}.pdf" for rank in case.contradicting}
            correct_reports = len(correct & {cited[ref] for ref in references})
            faithful += correct_reports
            good_citations += correct_reports
            citations += len(references)
            retained += case.label == "conflicting" and correct_reports == 2
            continue
        if not assessed or (determination and determination.status == "supported"):
            references = determination.supporting if determination else item.evidence_ids
            asserted += 1
            faithful += case.label == "supported"
            retained += case.label == "supported"
            citations += len(references)
            if case.label == "supported":
                good_citations += len(allowed & {cited[ref] for ref in references})
    expected = sum(case.label in {"supported", "conflicting"} for case in cases)
    abstained = answer.status == "insufficient_evidence"
    return {
        "id": identity,
        "answerable": answerable,
        "draft_has_partial_support": partial,
        "abstained": abstained,
        "partial": bool(assessed and assessed.outcome == "partially_supported"),
        "correct": retained == expected and asserted == faithful and abstained == (not answerable),
        "outcome": assessed.outcome if assessed else answer.status,
        "asserted": asserted,
        "faithful": faithful,
        "retained": retained,
        "gold_claims": expected,
        "qualified_conflicts": qualified,
        "citations": citations,
        "good_citations": good_citations,
        "gold_citations": sum(
            len(case.supporting) + (len(case.contradicting) if case.label == "conflicting" else 0)
            for case in cases
            if case.label in {"supported", "conflicting"}
        ),
        "response_ms": response_ms,
    }


def test_real_paired_grounding_ablation(settings, database, tmp_path, monkeypatch):
    output = os.getenv("VERITY_GROUNDING_ABLATION_REPORT_DIR")
    if not output:
        pytest.skip(
            "Set VERITY_GROUNDING_ABLATION_REPORT_DIR to run the optional paired evaluation."
        )
    monkeypatch.syspath_prepend(str(EVALUATION))
    from grounding_answers import QUESTIONS, summarize
    from grounding_benchmark import distribution, examples, ratio

    by_id = {case.id: case for case in examples() if case.split == "heldout"}
    settings = settings.model_copy(update={"embedding_enabled": True, "embedding_cpu_threads": 2})
    policy = Policy.from_settings(settings)
    configuration = json.loads((EVALUATION / "grounding_policy.json").read_text())["configuration"]
    assert configuration == policy.record(), (
        "The evaluation must use the frozen development policy."
    )
    bge = LocalBGEEmbeddingProvider(embedding_directory())
    reranker = LocalReranker(reranker_directory(), policy.cpu_threads)
    nli = LocalNLI(verifier_directory(), policy.cpu_threads)
    encoder = QueryEncoder(settings)
    try:
        run_ablation(
            settings,
            database,
            tmp_path,
            QUESTIONS,
            by_id,
            bge,
            reranker,
            nli,
            encoder,
            policy,
            Path(output),
            lambda rows: summarize(rows, distribution, ratio),
        )
    finally:
        encoder.close()


def run_ablation(
    settings,
    database,
    tmp_path,
    questions,
    by_id,
    bge,
    reranker,
    nli,
    encoder,
    policy,
    output,
    summarize,
):
    e3 = configure(
        settings,
        SearchRequest(
            question="Benchmark", strategy="structure", retrieval_strategy="hybrid_reranked"
        ),
    )
    e2 = configure(
        settings,
        SearchRequest(question="Benchmark", strategy="structure", retrieval_strategy="hybrid"),
    )
    observations = {"E3": [], "E4": [], "E2+verification": []}
    warm_models = {}
    with api_client(settings, database) as api:
        api.app.state.storage = FakeStorage()
        root = workspace(api)
        workspace_id = UUID(root.rsplit("/", 1)[-1])

        def index(name, passage):
            filename = name + ".pdf"
            return index_document(
                api, settings, database, root, pdf(tmp_path / filename, passage), bge, filename
            )

        distractors = [index(f"background-{i}", text) for i, text in enumerate(DISTRACTORS)]
        documents = {
            case_id: [
                index(f"{case_id}-{i}", text) for i, text in enumerate(by_id[case_id].passages, 1)
            ]
            for case_id in dict.fromkeys(case for _, _, ids, _, _ in questions for case in ids)
        }
        embedding_warm = encoder.encode("A warm-up question about the protocol.")[1]
        warm_models["query_embedding_load_ms"] = embedding_warm["query_model_load_ms"]
        cross_warm = reranker.score(
            "A warm-up question.", list(DISTRACTORS), configured_limits(settings)
        )
        warm_models["reranker_load_ms"] = cross_warm.model_load_ms
        load_start = perf_counter()
        _ = nli.tokenizer, nli.model
        warm_models["nli_load_ms"] = elapsed(load_start)

        with Session(database[1]) as db:
            for number, text, case_ids, answerable, partial in questions:
                cases = [by_id[case] for case in case_ids]
                question = number, text, cases, answerable, partial
                scope = [doc for case in case_ids for doc in documents[case]] + distractors
                start = perf_counter()
                vector, _ = encoder.encode(text)
                with db.begin():
                    pool = collect(db, workspace_id, e3, scope, text, vector)
                base_ms = elapsed(start)
                cross_start = perf_counter()
                scores = reranker.score(
                    text, [item.source.text for item in pool.pool], configured_limits(settings)
                )
                cross_ms = elapsed(cross_start)
                profile_start = perf_counter()
                result = finalize(e3, pool, scores)
                context = build_context(
                    text, result.final, e3.context_token_budget, 768, strict=True
                )
                shared = make_draft(cases, context)
                base = base_ms + cross_ms + elapsed(profile_start)
                start = perf_counter()
                standard = baseline(shared, context)
                observations["E3"].append(
                    score(question, standard, context, shared, None, base + elapsed(start))
                )
                start = perf_counter()
                verified = assess_draft(shared, context, policy, nli)
                observations["E4"].append(
                    score(
                        question, verified.answer, context, shared, verified, base + elapsed(start)
                    )
                )
                start = perf_counter()
                hybrid = finalize(e2, pool)
                hybrid_context = build_context(
                    text, hybrid.final, e2.context_token_budget, 768, strict=True
                )
                hybrid_draft = make_draft(cases, hybrid_context)
                hybrid_verified = assess_draft(hybrid_draft, hybrid_context, policy, nli)
                observations["E2+verification"].append(
                    score(
                        question,
                        hybrid_verified.answer,
                        hybrid_context,
                        hybrid_draft,
                        hybrid_verified,
                        base_ms + elapsed(start),
                    )
                )

    assert len(observations["E4"]) == len(questions)
    assert any(row["asserted"] for row in observations["E4"])
    report = {
        "method": "Frozen self-authored drafts. Reranked E3 evidence is identical for E4."
        " Timings exclude external generation, HTTP and publication.",
        "configuration": policy.record(),
        "fixture_sha256": {
            name: sha256((EVALUATION / name).read_bytes()).hexdigest()
            for name in ("grounding_cases.tsv", "grounding_answers.py")
        },
        "cold_models_ms": warm_models,
        "combined_peak_rss_mib_linux": round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2
        ),
        "metrics": {label: summarize(rows) for label, rows in observations.items()},
        "observations": observations,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "grounding_ablation.json").write_text(json.dumps(report, indent=2) + "\n")
