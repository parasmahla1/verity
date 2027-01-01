import asyncio
from threading import Event
from time import sleep

import pytest
from pydantic import ValidationError
from test_research import source

from app.embedding.assets import ModelUnavailable
from app.services.research.drafts import Draft, DraftClaim, prepare
from app.services.research.generation import PassageQuote, build_context
from app.services.research.grounding import Policy, assess_draft, associate
from app.services.research.verifying import VerificationExecutor
from app.verification.assets import model_directory
from app.verification.consistency import combined_comparison, compare
from app.verification.model import Assessment, Limits, LocalNLI, Pair, Predictions, Window


class FixedNLI:
    def __init__(self, label=lambda pair: "entailment", *, complete=True):
        self.label = label
        self.complete = complete

    def predict(self, pairs, limits, cancelled):
        rows = []
        for pair in pairs:
            scores = dict.fromkeys(("entailment", "neutral", "contradiction"), 0.01)
            scores[self.label(pair)] = 0.98
            window = Window(tuple((0, len(text)) for text in pair.premises), 24, scores)
            rows.append(Assessment(pair, (window,), self.complete))
        return Predictions(rows)


def context(*passages):
    return build_context("Question?", [source(t, i) for i, t in enumerate(passages, 1)], 18000, 768)


def draft(*claims):
    return Draft(status="answered", claims=list(claims))


def claim(text, *evidence, quote=None):
    return DraftClaim(
        text=text,
        evidence_ids=list(evidence or ("E1",)),
        supporting_quotes=[PassageQuote(evidence_id="E1", quote=quote)] if quote else [],
    )


@pytest.mark.parametrize(
    ("text", "identities", "quote", "reason"),
    [
        ("The sample dried.", ("E1",), "The sample dried.", None),
        ("Could it dry?", ("E1",), None, "malformed_claim"),
        ("The sample dried and it shrank.", ("E1",), None, "compound_claim"),
        ("The sample dried.", ("E77",), None, "invalid_evidence_reference"),
        ("The sample dried.", ("E1",), "The sample spread.", "invalid_quotation"),
        ("The sample dried [E1].", ("E1",), None, "malformed_claim"),
    ],
)
def test_claim_integrity(text, identities, quote, reason):
    item = claim(text, *identities, quote=quote)
    result = prepare(draft(item, item), context("The sample dried."), 6)
    assert len(result) == 1 and result[0].id == "C1"
    assert result[0].rejection == reason


@pytest.mark.parametrize("text", ["", "   ", "a" * 481])
def test_strict_schema_bounds_and_prevents_free_text(text):
    with pytest.raises(ValidationError):
        claim(text)
    with pytest.raises(ValidationError):
        Draft.model_validate({"status": "answered", "claims": [], "limitations": ["Unverified"]})


@pytest.mark.parametrize(
    ("claim_text", "premise", "rule"),
    [
        (
            "Aster reached 92% accuracy.",
            "Aster reached 82% accuracy.",
            "same_scope_quantity_mismatch",
        ),
        ("Aster reached 0.92 accuracy.", "Aster reached 92% accuracy.", "quantities_match"),
        ("Aster reached 92% accuracy.", "Hazel reached 82% accuracy.", "quantities_unresolved"),
        ("Aster reached 92% at 8 V.", "Aster reached 84% at 9 V.", "quantities_unresolved"),
        ("The offset was -3 meters.", "The offset was -2 meters.", "same_scope_quantity_mismatch"),
        (
            "The trial was on 2024-05-01.",
            "The trial was on 2024-05-02.",
            "same_scope_quantity_mismatch",
        ),
        ("The mass was 8 kg.", "The mass was 8 seconds.", "unit_mismatch"),
        ("The trial lasted 1 min.", "The trial lasted 60 s.", "quantities_match"),
        ("The trial took at least 20 s.", "The trial took at least 14 s.", "quantities_unresolved"),
    ],
)
def test_quantity_checks(claim_text, premise, rule):
    assert compare(claim_text, premise)[0][0] == rule


def test_association_prefers_cited_context_and_bounds_uncited_checks():
    ctx = context("A.", "B.", "C.")
    item = prepare(draft(claim("Something happened.", "E3")), ctx, 6)[0]
    sources = {row.evidence_id: row.source for row in ctx.selections}
    assert [pair.evidence_ids for pair in associate(item, sources, 2)] == [("E3",), ("E1",)]


def test_partial_answers_rebind_citations_and_never_publish_unsupported_text(settings):
    policy = Policy.from_settings(settings)
    first, second = "The pilot ended.", "The actuator was green."
    ctx = context(first, second)
    response = assess_draft(
        draft(claim(first, "E2", quote=None), claim("The actuator was red.", "E2")),
        ctx,
        policy,
        FixedNLI(lambda p: "entailment" if p.premises[0] == p.hypothesis else "neutral"),
    )
    assert response.outcome == "partially_supported"
    assert response.answer.evidence_ids == ["E1"]
    assert not response.answer.citations
    assert "red" not in response.answer.answer
    assert [item.status for item in response.claims] == ["supported", "insufficient"]


def test_exact_quote_uses_its_own_assessment_in_addition_to_context(settings):
    first = "The pilot ended."
    result = assess_draft(
        draft(claim(first, quote=first)),
        context(f"Records. {first}"),
        Policy.from_settings(settings),
        FixedNLI(),
    )
    assert result.answer.citations[0].quote == first
    details = result.claims[0].assessments
    assert [entry["quotation_only"] for entry in details] == [False, True]
    assert details[1]["windows"][0]["source_spans"] == ((9, 25),)


def test_conflicting_reports_are_attributed_and_have_citations(settings):
    first, second = "Finch achieved 92% accuracy on Delta.", "Finch achieved 84% accuracy on Delta."
    response = assess_draft(
        draft(claim(first)),
        context(first, second),
        Policy.from_settings(settings),
        FixedNLI(),
    )
    assert response.outcome == "conflicting_evidence"
    assert response.claims[0].status == "conflicting"
    assert response.answer.evidence_ids == ["E1", "E2"]
    assert [item.quote for item in response.answer.citations] == [first, second]
    assert "reports" in response.answer.answer and "discrepancy" in response.answer.answer


def test_limited_multi_evidence_comparison(settings):
    first, second = "Lark achieved 92% accuracy on Delta.", "Finch achieved 84% accuracy on Delta."
    text = "Lark outperformed Finch in accuracy on Delta."
    assert combined_comparison(text, (first, second))
    assert not combined_comparison(text, (first, second.replace("Delta", "Park")))
    response = assess_draft(
        draft(claim(text, "E1", "E2")),
        context(first, second),
        Policy.from_settings(settings),
        FixedNLI(lambda _: "neutral"),
    )
    assert response.outcome == "supported"
    assert response.answer.evidence_ids == ["E1", "E2"]


@pytest.mark.parametrize(
    ("label", "complete", "status"),
    [
        ("entailment", False, "insufficient"),
        ("neutral", True, "insufficient"),
        ("contradiction", True, "contradicted"),
    ],
)
def test_rejected_claim_never_published(settings, label, complete, status):
    result = assess_draft(
        draft(claim("The door closed.")),
        context("The door stayed open."),
        Policy.from_settings(settings),
        FixedNLI(lambda _: label, complete=complete),
    )
    assert result.claims[0].status == status and result.outcome == "insufficient_evidence"
    assert result.answer.evidence_ids == [] and "door" not in result.answer.answer


@pytest.mark.parametrize("fault", ["association", "scores", "offsets", "coverage", "limit"])
def test_verifier_rejects_invalid_assessments(settings, fault):
    class Broken:
        def predict(self, pairs, limits, cancelled):
            if fault == "association":
                return Predictions([])
            pair = pairs[0]
            window = Window(
                ((0, len(pair.premises[0]) + (fault == "offsets")),),
                5,
                {
                    "entailment": float("nan") if fault == "scores" else 1,
                    "neutral": 0,
                    "contradiction": 0,
                },
            )
            rows = [] if fault == "coverage" else [window] * (4 if fault == "limit" else 1)
            return Predictions([Assessment(pair, tuple(rows), True)])

    with pytest.raises(ValueError):
        assess_draft(
            draft(claim("The door closed.")),
            context("The door stayed open."),
            Policy.from_settings(settings),
            Broken(),
        )


@pytest.mark.anyio
async def test_missing_verifier_assets_and_timeout_fail_closed(settings, tmp_path):
    verifier = VerificationExecutor(settings)
    ctx = context("The door stayed open.")
    value = draft(claim("The door closed."))
    claims = prepare(value, ctx, 6)
    stop = Event()

    class Slow:
        def predict(self, pairs, limits, cancelled):
            while not cancelled():
                sleep(0.002)
            stop.set()
            raise RuntimeError("Private infrastructure error")

    try:
        verifier.model = LocalNLI(tmp_path, 1)
        missing = await verifier.verify(claims, ctx, value, 0)
        assert missing.error == "verifier_assets_unavailable"
        assert missing.claims[0].status == "verification_error"
        verifier.timeout = 0.03
        verifier.model = Slow()
        pending = asyncio.create_task(verifier.verify(claims, ctx, value, 0))
        await asyncio.sleep(0)
        busy = await verifier.verify(claims, ctx, value, 0)
        assert busy.error == "verifier_busy"
        timed = await pending
        assert timed.error == "verifier_timeout"
        assert timed.outcome == "verification_unavailable"
        assert "door" not in timed.answer.answer and "Private" not in str(timed.record())
        for _ in range(100):
            if stop.is_set():
                break
            await asyncio.sleep(0.002)
        assert stop.is_set()
    finally:
        verifier.close()


@pytest.mark.real_nli
def test_real_pinned_nli_labels_probabilities_and_native_windows(settings):
    if not model_directory().is_dir():
        pytest.skip("Install the pinned verifier assets and set NLI_MODEL_CACHE_DIR.")
    model = LocalNLI(model_directory(), settings.embedding_cpu_threads)
    hypothesis = "The pump was installed."
    cases = [
        "The pump was installed in April.",
        "The pump was never installed.",
        "The inspection took three hours.",
    ]
    result = model.predict(
        [Pair(("E1",), (part,), hypothesis) for part in cases], Limits(batch_size=2)
    )
    assert [item.windows[0].label for item in result.assessments] == [
        "entailment",
        "contradiction",
        "neutral",
    ]
    assert result.model_load_ms > 0 and result.inference_ms > 0
    for item in result.assessments:
        item.windows[0].validate()
    text = "analytical " * 650 + "The pump was installed."
    pair = Pair(("E1",), (text,), hypothesis)
    limited = model.predict([pair], Limits(windows=1)).assessments[0]
    assert not limited.complete and limited.windows[0].tokens == 512
    full = model.predict([pair], Limits()).assessments[0]
    assert full.complete and full.windows[-1].source_spans[0][1] == len(text)
    assert full.windows[1].source_spans[0][0] < full.windows[0].source_spans[0][1]
    assert full.windows[1].premise_token_span[0] < full.windows[0].premise_token_span[1]
    with pytest.raises(ModelUnavailable):
        LocalNLI(model.directory / "missing", 2).predict([pair], Limits())
