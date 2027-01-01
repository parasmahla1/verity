"""Independent answer-level annotations for paired, frozen structured drafts."""

QUESTIONS = (
    ("Q01", "What happened to the upper leaves?", ("H01",), True, False),
    (
        "Q02",
        "When did the eastern branch open after inspection?",
        ("H02",),
        False,
        False,
    ),
    ("Q03", "Was the specimen disinfected?", ("H03",), False, False),
    (
        "Q04",
        "What was Juniper’s Basin accuracy, and was Vireo’s Quarry accuracy replicated?",
        ("H04", "H05"),
        True,
        True,
    ),
    ("Q05", "Compare Alder and Rowan on Summit precision.", ("H14",), True, False),
    (
        "Q06",
        "What do the reports say about Finch accuracy on Harbor?",
        ("H13",),
        True,
        False,
    ),
    ("Q07", "How long did the flush last?", ("H07",), True, False),
    ("Q08", "Did dampness cause the detector failures?", ("H22",), False, False),
    ("Q09", "What happened to the service hatch?", ("H29",), True, False),
    ("Q10", "Compare Kite and Tern on Shoal accuracy.", ("H15",), False, False),
    ("Q11", "What occurred during incubation?", ("H38",), True, False),
    ("Q12", "What was the signed displacement?", ("H32",), True, False),
    ("Q13", "Was the amber lever installed?", ("H35",), False, False),
    ("Q14", "How long did the shutter stay open?", ("H24",), True, False),
)
# Q02 asks when an event occurred. The source reports that the branch remained closed.
# Q04 has a documented Juniper result and no evidence that Vireo’s result was replicated.


def summarize(rows, distribution, ratio):
    count = len(rows)
    answered = sum(not row["abstained"] for row in rows)
    abstained = count - answered
    true_abstain = sum(row["abstained"] and not row["answerable"] for row in rows)
    unavailable = sum(not row["answerable"] for row in rows)
    asserted = sum(row["asserted"] for row in rows)
    faithful = sum(row["faithful"] for row in rows)
    citations = sum(row["citations"] for row in rows)
    good_citations = sum(row["good_citations"] for row in rows)
    gold_citations = sum(row["gold_citations"] for row in rows)
    return {
        "questions": count,
        "all_required_and_no_unsupported": sum(row["correct"] for row in rows),
        "asserted_claims": asserted,
        "faithful_claims": faithful,
        "claim_faithfulness": ratio(faithful, asserted),
        "unsupported_claim_rate": ratio(asserted - faithful, asserted),
        "citations": citations,
        "supported_citations": good_citations,
        "citation_support_precision": ratio(good_citations, citations),
        "citation_support_recall": ratio(good_citations, gold_citations),
        "gold_claim_coverage": ratio(
            sum(row["retained"] for row in rows),
            sum(row["gold_claims"] for row in rows),
        ),
        "qualified_conflicts": sum(row["qualified_conflicts"] for row in rows),
        "partial_responses": sum(row["partial"] for row in rows),
        "answer_coverage": ratio(answered, count),
        "answers": answered,
        "true_abstentions": true_abstain,
        "abstentions": abstained,
        "unanswerable": unavailable,
        "false_abstentions": abstained - true_abstain,
        "abstention_precision": ratio(true_abstain, abstained),
        "abstention_recall": ratio(true_abstain, unavailable),
        "abstention_f1": ratio(2 * true_abstain, abstained + unavailable),
        "false_abstention_rate": ratio(abstained - true_abstain, count - unavailable),
        "response_latency_ms": distribution([row["response_ms"] for row in rows]),
    }
