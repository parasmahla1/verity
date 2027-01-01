import logging
from time import perf_counter

from anyio import WouldBlock, to_thread
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import ApplicationError
from app.core.permissions import Permission
from app.services.research.drafts import Draft, prepare
from app.services.research.generation import build_context, insufficient, validate
from app.services.research.grounding import ABSTENTION, Grounded, Policy
from app.services.research.grounding import elapsed as grounding_elapsed
from app.services.research.history import (
    FAILURES,
    finish,
    lock_sources,
    mark_failed,
    ongoing,
    owner,
    run_for,
    stage,
)
from app.services.research.hybrid import RankedPool, branch_metrics, collect, elapsed, finalize
from app.services.research.retrieval import scope_counts
from app.services.workspaces import require_access

logger = logging.getLogger(__name__)


async def in_db(app, operation, *args):
    def call():
        with app.state.session_factory() as db:
            return operation(db, *args)

    return await to_thread.run_sync(call)


def corpus(db, workspace, user, body, config, conversation=None, identity=None):
    with db.begin():
        db.execute(text("SET LOCAL statement_timeout = '8s'"))
        require_access(db, workspace, user, Permission.RESEARCH_QUERY, write=True)
        if conversation is not None:
            owner(db, workspace, user, conversation)
        if identity is not None:
            row = run_for(db, workspace, user, identity, lock=True)
            ongoing(row)
            row.status = "retrieving"
        return scope_counts(db, workspace, config, body.document_ids)


def rank(db, workspace, user, body, config, vector):
    with db.begin():
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        db.execute(text("SET LOCAL statement_timeout = '8s'"))
        require_access(db, workspace, user, Permission.RESEARCH_QUERY, write=True)
        return collect(db, workspace, config, body.document_ids, body.question, vector)


def check_results(db, workspace, user, config, ids, final):
    with db.begin():
        db.execute(text("SET LOCAL statement_timeout = '8s'"))
        require_access(db, workspace, user, Permission.RESEARCH_QUERY, write=True)
        lock_sources(
            db, workspace, config, ids, [(item.document_id, item.chunk_set_id) for item in final]
        )


def reserve(app):
    try:
        app.state.research_limit.acquire_nowait()
    except WouldBlock:
        raise ApplicationError(
            429, "research_busy", "Research is busy. Try again in a moment."
        ) from None


async def gather(app, workspace, user, body, config, counts, metrics, emit=None):
    started = perf_counter()
    metrics |= {"requested_strategy": config.retrieval_strategy, "actual_strategy": None}
    vector = None
    if counts[0] and config.retrieval_strategy != "lexical":
        vector, measured = await app.state.query_encoder.embed(body.question)
        metrics |= measured
    ranked = (
        await in_db(app, rank, workspace, user, body, config, vector)
        if counts[0]
        else RankedPool([], [], branch_metrics(config, counts))
    )
    metrics |= ranked.metrics
    if emit and config.pipeline:
        for field, name in (
            ("semantic_retrieval_ms", "semantic_retrieval_completed"),
            ("lexical_retrieval_ms", "lexical_retrieval_completed"),
            ("rank_fusion_ms", "rank_fusion_completed"),
        ):
            if field in ranked.metrics:
                await emit(name, {"duration_ms": ranked.metrics[field]})
    scores = None
    if config.retrieval_strategy == "hybrid_reranked" and ranked.pool:
        reranking_start = perf_counter()
        if emit:
            await emit("reranking_started", {"candidate_count": len(ranked.pool)})
        try:
            scores = await app.state.reranker.rerank(
                body.question, [item.source.text for item in ranked.pool]
            )
        finally:
            metrics["reranking_ms"] = elapsed(reranking_start)
        if emit:
            await emit("reranking_completed", {"duration_ms": metrics["reranking_ms"]})
    result = finalize(config, ranked, scores)
    metrics |= result.metrics | {"retrieval_total_ms": elapsed(started)}
    return result


async def search(app, workspace, user, body, config):
    reserve(app)
    try:
        counts = await in_db(app, corpus, workspace, user, body, config)
        metrics = {}
        result = await gather(app, workspace, user, body, config, counts, metrics)
        await in_db(app, check_results, workspace, user, config, body.document_ids, result.final)
        return result, metrics
    finally:
        app.state.research_limit.release()


async def execute(app, workspace, user, conversation, identity, body, config, emit, strict=False):
    started = perf_counter()
    metrics = {}
    reserved = False
    await emit("request_started", {"run_id": identity})
    try:
        reserve(app)
        reserved = True
        await emit(
            "retrieval_started",
            {
                "mode": config.mode,
                "strategy": config.strategy,
                "retrieval_strategy": config.retrieval_strategy,
            },
        )
        counts = await in_db(
            app,
            corpus,
            workspace,
            user,
            body,
            config,
            conversation,
            identity,
        )
        result = await gather(app, workspace, user, body, config, counts, metrics, emit)
        logger.info(
            "Research retrieval completed",
            extra={
                "fields": {
                    "run_id": str(identity),
                    "configuration_hash": config.fingerprint,
                    **metrics,
                }
            },
        )
        await emit("retrieval_completed", metrics)
        settings = app.state.settings
        measured = perf_counter()
        context = build_context(
            body.question,
            result.final,
            config.context_token_budget,
            settings.llm_max_output_tokens,
            strict=strict,
        )
        metrics |= {
            "context_ms": round((perf_counter() - measured) * 1000, 2),
            "context_count": len(context.evidence_ids),
            "context_token_estimate": context.token_estimate,
        }
        provider = app.state.llm
        profile = provider.profile() if context.evidence_ids else None
        await in_db(
            app,
            stage,
            workspace,
            user,
            identity,
            config,
            body.document_ids,
            context,
            result,
            metrics,
            profile,
            strict,
        )
        await emit("context_prepared", {"context_count": len(context.evidence_ids)})
        draft = None
        grounding = None
        if context.evidence_ids:
            await emit("generation_started", {"model": profile["model"]})
            generation_started = perf_counter()
            try:
                generated = (
                    await provider.generate_draft(context, settings.grounding_max_claims)
                    if strict
                    else await provider.generate(context)
                )
            finally:
                metrics["generation_ms"] = round((perf_counter() - generation_started) * 1000, 2)
            metrics |= generated.metrics
            profile = generated.profile
            if strict:
                draft = Draft.model_validate(generated.answer)
            else:
                answer = validate(generated.answer, context)
        elif not metrics["eligible_documents"]:
            answer = insufficient(
                "No documents are indexed for this configuration. Finish indexing sources."
            )
        else:
            answer = insufficient(
                "No matching evidence was available for the selected search profile."
            )
        if strict:
            await emit("verification_started", {})
            fields = {"workspace_id": str(workspace), "run_id": str(identity)}
            logger.info("Claim verification requested", extra={"fields": fields})
            if draft is None:
                draft = Draft(status="insufficient_evidence", claims=[])
            claim_start = perf_counter()
            claims = prepare(draft, context, settings.grounding_max_claims)
            claim_ms = grounding_elapsed(claim_start)
            await emit("claims_prepared", {"claim_count": len(claims)})
            if claims and draft.status != "insufficient_evidence":
                await emit("evidence_assessment_started", {"claim_count": len(claims)})
                grounding = await app.state.verifier.verify(claims, context, draft, claim_ms)
            else:
                answer = insufficient(ABSTENTION)
                grounding = Grounded(
                    answer,
                    "insufficient_evidence",
                    [],
                    Policy.from_settings(settings).record(),
                    {"claim_preparation_ms": claim_ms},
                    claim_ms,
                )
            answer = grounding.answer
            summary = grounding.summary()
            await emit("verification_completed", summary)
            await emit("final_answer_prepared", {"status": grounding.outcome})
            metrics["verification_ms"] = grounding.duration_ms
            logger.info(
                "Claim verification completed",
                extra={
                    "fields": fields
                    | summary
                    | grounding.timings
                    | {
                        "model": grounding.configuration["model"],
                        "error": grounding.error,
                        "quantity_mismatches": sum(
                            "same_scope_quantity_mismatch" in claim.reasons
                            for claim in grounding.claims
                        ),
                    }
                },
            )
        metrics["total_ms"] = round((perf_counter() - started) * 1000, 2)
        result = await in_db(
            app,
            finish,
            workspace,
            user,
            identity,
            config,
            body.document_ids,
            answer,
            metrics,
            profile,
            grounding,
        )
        await emit("response_completed", result)
        logger.info("Research completed", extra={"fields": {"run_id": str(identity), **metrics}})
    except (TimeoutError, ApplicationError, SQLAlchemyError, ValueError) as error:
        code = error.code if isinstance(error, ApplicationError) else "research_unavailable"
        metrics["failure_component"] = (
            "reranker"
            if code.startswith(("reranker_", "reranking_"))
            else "lexical"
            if code == "lexical_retrieval_unavailable"
            else "semantic"
            if code.startswith(("embedding_", "semantic_retrieval_"))
            else None
        )
        metrics["total_ms"] = round((perf_counter() - started) * 1000, 2)
        await in_db(app, mark_failed, identity, code, metrics)
        message = FAILURES.get(code, str(error) if isinstance(error, ApplicationError) else None)
        await emit("request_failed", {"run_id": identity, "code": code, "message": message})
        logger.warning(
            "Research request failed",
            extra={
                "fields": {
                    "run_id": str(identity),
                    "configuration_hash": config.fingerprint,
                    "code": code,
                    **metrics,
                }
            },
        )
    finally:
        if reserved:
            app.state.research_limit.release()
