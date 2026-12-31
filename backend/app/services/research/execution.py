import logging
from time import perf_counter

from anyio import WouldBlock, to_thread
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import ApplicationError
from app.core.permissions import Permission
from app.services.research.generation import build_context, insufficient, validate
from app.services.research.history import (
    FAILURES,
    finish,
    mark_failed,
    ongoing,
    owner,
    run_for,
    stage,
)
from app.services.research.retrieval import retrieve, scope_counts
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
        db.execute(text("SET LOCAL statement_timeout = '8s'"))
        require_access(db, workspace, user, Permission.RESEARCH_QUERY, write=True)
        return retrieve(db, workspace, config, body.document_ids, vector)


def reserve(app):
    try:
        app.state.research_limit.acquire_nowait()
    except WouldBlock:
        raise ApplicationError(
            429, "research_busy", "Research is busy. Try again in a moment."
        ) from None


async def search(app, workspace, user, body, config):
    reserve(app)
    try:
        counts = await in_db(app, corpus, workspace, user, body, config)
        if counts[0] == 0:
            return [], {
                "eligible_documents": 0,
                "excluded_documents": counts[1],
                "eligible_chunks": 0,
                "candidate_count": 0,
                "retrieval_ms": 0,
                "requested_mode": config.mode,
                "actual_mode": None,
                "fallback_reason": None,
            }
        vector, measured = await app.state.query_encoder.embed(body.question)
        candidates, stats = await in_db(app, rank, workspace, user, body, config, vector)
        return candidates, measured | stats
    finally:
        app.state.research_limit.release()


async def execute(app, workspace, user, conversation, identity, body, config, emit):
    started = perf_counter()
    metrics = {}
    reserved = False
    await emit("request_started", {"run_id": identity})
    try:
        reserve(app)
        reserved = True
        await emit("retrieval_started", {"mode": config.mode, "strategy": config.strategy})
        eligible, excluded, total = await in_db(
            app,
            corpus,
            workspace,
            user,
            body,
            config,
            conversation,
            identity,
        )
        if not eligible:
            candidates = []
            metrics |= {
                "eligible_documents": 0,
                "excluded_documents": excluded,
                "eligible_chunks": total,
                "candidate_count": 0,
                "retrieval_ms": 0,
                "requested_mode": config.mode,
                "actual_mode": None,
                "fallback_reason": None,
            }
        else:
            vector, measured = await app.state.query_encoder.embed(body.question)
            metrics |= measured
            candidates, measured = await in_db(app, rank, workspace, user, body, config, vector)
            metrics |= measured
        await emit("retrieval_completed", metrics)
        settings = app.state.settings
        measured = perf_counter()
        context = build_context(
            body.question,
            candidates,
            config.context_token_budget,
            settings.llm_max_output_tokens,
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
            metrics,
            profile,
        )
        await emit("context_prepared", {"context_count": len(context.evidence_ids)})
        if context.evidence_ids:
            await emit("generation_started", {"model": profile["model"]})
            generation_started = perf_counter()
            try:
                generated = await provider.generate(context)
            finally:
                metrics["generation_ms"] = round((perf_counter() - generation_started) * 1000, 2)
            metrics |= generated.metrics
            profile = generated.profile
            answer = validate(generated.answer, context)
        elif not eligible:
            answer = insufficient(
                "No documents are indexed for this configuration. Finish indexing sources."
            )
        else:
            answer = insufficient("No usable evidence fit the selected context.")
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
        )
        await emit("response_completed", result)
        logger.info("Research completed", extra={"fields": {"run_id": str(identity), **metrics}})
    except (TimeoutError, ApplicationError, SQLAlchemyError, ValueError) as error:
        code = error.code if isinstance(error, ApplicationError) else "research_unavailable"
        metrics["total_ms"] = round((perf_counter() - started) * 1000, 2)
        await in_db(app, mark_failed, identity, code, metrics)
        message = FAILURES.get(code, str(error) if isinstance(error, ApplicationError) else None)
        await emit("request_failed", {"run_id": identity, "code": code, "message": message})
        logger.warning(
            "Research request failed", extra={"fields": {"run_id": str(identity), "code": code}}
        )
    finally:
        if reserved:
            app.state.research_limit.release()
