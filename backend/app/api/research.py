import asyncio
import logging
from contextlib import suppress
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from anyio import CancelScope
from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import StreamingResponse

from app.api.auth import CurrentUser
from app.core.exceptions import ApplicationError
from app.core.permissions import Permission
from app.db.session import DatabaseSession
from app.embedding.profile import BGE
from app.models.documents import Document, StorageStatus
from app.models.research import Conversation, RetrievalRun, VerificationRun
from app.services.research import execution, history
from app.services.research.citations import ResolvedCitation, resolve
from app.services.research.retrieval import QuestionRequest, SearchRequest, configure, eligible_sets
from app.services.workspaces import require_access

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["research"])
Page = Annotated[int, Query(ge=1, le=1000)]
PRIVATE = {"Cache-Control": "private, no-store"}
logger = logging.getLogger(__name__)


class ConversationInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    title: str = Field(default=history.NEW_TITLE, min_length=1, max_length=120)


@router.post("/conversations", status_code=201)
def create(
    workspace_id: UUID,
    db: DatabaseSession,
    user: CurrentUser,
    body: ConversationInput,
    response: Response,
):
    response.headers.update(PRIVATE)
    with db.begin():
        require_access(db, workspace_id, user, Permission.CONVERSATIONS_MANAGE, write=True)
        row = Conversation(workspace_id=workspace_id, created_by=user.id, title=body.title)
        db.add(row)
        db.flush()
        return history.conversation_view(row)


@router.get("/conversations")
def conversations(
    workspace_id: UUID, db: DatabaseSession, user: CurrentUser, response: Response, page: Page = 1
):
    response.headers.update(PRIVATE)
    with db.begin():
        require_access(db, workspace_id, user, Permission.CONVERSATIONS_MANAGE)
        rows = list(
            db.scalars(
                select(Conversation)
                .where(
                    Conversation.workspace_id == workspace_id,
                    Conversation.created_by == user.id,
                )
                .order_by(Conversation.updated_at.desc(), Conversation.id)
                .offset((page - 1) * 25)
                .limit(26)
            )
        )
        return {
            "items": [history.conversation_view(item) for item in rows[:25]],
            "page": page,
            "has_next": len(rows) > 25,
        }


@router.get("/conversations/{conversation_id}")
def detail(
    workspace_id: UUID,
    conversation_id: UUID,
    db: DatabaseSession,
    user: CurrentUser,
    response: Response,
):
    response.headers.update(PRIVATE)
    with db.begin():
        return history.conversation_view(history.owner(db, workspace_id, user, conversation_id))


@router.patch("/conversations/{conversation_id}")
def rename(
    workspace_id: UUID,
    conversation_id: UUID,
    db: DatabaseSession,
    user: CurrentUser,
    body: ConversationInput,
    response: Response,
):
    response.headers.update(PRIVATE)
    with db.begin():
        row = history.owner(db, workspace_id, user, conversation_id, write=True)
        row.title = body.title
        db.flush()
        return history.conversation_view(row)


@router.delete("/conversations/{conversation_id}", status_code=204)
def remove(workspace_id: UUID, conversation_id: UUID, db: DatabaseSession, user: CurrentUser):
    with db.begin():
        db.delete(history.owner(db, workspace_id, user, conversation_id, write=True))
    return Response(status_code=204, headers=PRIVATE)


@router.get("/conversations/{conversation_id}/messages")
def messages(
    workspace_id: UUID,
    conversation_id: UUID,
    db: DatabaseSession,
    user: CurrentUser,
    response: Response,
    page: Page = 1,
):
    response.headers.update(PRIVATE)
    with db.begin():
        # Serialize reads with destructive source changes and membership updates.
        history.owner(db, workspace_id, user, conversation_id, write=True)
        history.expire(db, conversation_id)
        rows = list(
            db.scalars(
                select(RetrievalRun)
                .where(
                    RetrievalRun.conversation_id == conversation_id,
                )
                .order_by(RetrievalRun.created_at.desc(), RetrievalRun.id.desc())
                .offset((page - 1) * 10)
                .limit(11)
                .with_for_update()
            )
        )
        return {
            "items": [history.turn(db, row) for row in reversed(rows[:10])],
            "page": page,
            "has_next": len(rows) > 10,
        }


@router.get("/conversations/{conversation_id}/messages/{message_id}/citations/{evidence_id}")
def citation(
    workspace_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    evidence_id: Annotated[str, Path(pattern=r"^E[1-9][0-9]{0,6}$")],
    db: DatabaseSession,
    user: CurrentUser,
    response: Response,
) -> ResolvedCitation:
    response.headers.update(PRIVATE)
    with db.begin():
        history.owner(db, workspace_id, user, conversation_id, write=True)
        evidence = resolve(db, workspace_id, conversation_id, message_id, evidence_id)
    logger.info(
        "Citation resolved",
        extra={
            "fields": {
                "message_id": str(message_id),
                "precision": evidence.precision,
                "page_count": len(evidence.pages),
            }
        },
    )
    return evidence


def traced(db, workspace, user, identity):
    with db.begin():
        require_access(db, workspace, user, Permission.CONVERSATIONS_MANAGE, write=True)
        row = history.run_for(db, workspace, user, identity, lock=True)
        info = history.turn(db, row)
        pipeline = row.configuration.get("pipeline") or {}
        return {
            "id": row.id,
            "status": info["status"],
            "failure_code": info["failure_code"],
            "configuration": row.configuration,
            "configuration_hash": row.configuration_hash,
            "scope": row.requested_scope,
            "metrics": row.metrics,
            "llm": row.llm_profile,
            "prompt_version": row.prompt_version,
            "embedding": {"model": BGE.model, "revision": BGE.revision},
            "reranker": {
                "model": pipeline["reranker_model"],
                "revision": pipeline["reranker_revision"],
                "input_policy": pipeline["reranker_input_policy"],
            }
            if pipeline.get("reranker_revision")
            else None,
            "candidates": history.sources(db, row) if row.status != "invalidated" else [],
        }


@router.get("/retrieval-runs/{run_id}")
def trace(
    workspace_id: UUID, run_id: UUID, db: DatabaseSession, user: CurrentUser, response: Response
):
    response.headers.update(PRIVATE)
    return traced(db, workspace_id, user, run_id)


def verification_record(db, workspace, user, run_id):
    require_access(db, workspace, user, Permission.CONVERSATIONS_MANAGE, write=True)
    row = history.run_for(db, workspace, user, run_id, lock=True)
    trace = db.get(VerificationRun, run_id)
    if not trace or row.status != "completed":
        raise ApplicationError(404, "verification_not_found", "Verification trace not found.")
    identities = {
        identity
        for claim in trace.record["claims"]
        for assessment in claim["assessments"]
        for identity in assessment["evidence_ids"]
    }
    evidence = {
        item["evidence_id"]: item
        for item in history.sources(db, row)
        if item["evidence_id"] in identities
    }
    if identities != evidence.keys():
        raise ApplicationError(404, "verification_not_found", "Verification trace is unavailable.")
    return row, trace, evidence


@router.get("/retrieval-runs/{run_id}/verification")
def verification(
    workspace_id: UUID, run_id: UUID, db: DatabaseSession, user: CurrentUser, response: Response
):
    response.headers.update(PRIVATE)
    with db.begin():
        _, trace, evidence = verification_record(db, workspace_id, user, run_id)
        return trace.record | {
            "message_id": trace.message_id,
            "evidence": {
                identity: {
                    key: item[key]
                    for key in (
                        "document_id",
                        "document_name",
                        "page_start",
                        "page_end",
                        "cited",
                    )
                }
                for identity, item in evidence.items()
            },
        }


@router.get("/retrieval-runs/{run_id}/verification/evidence/{evidence_id}")
def verification_evidence(
    workspace_id: UUID,
    run_id: UUID,
    evidence_id: Annotated[str, Path(pattern=r"^E[1-9][0-9]{0,6}$")],
    db: DatabaseSession,
    user: CurrentUser,
    response: Response,
) -> ResolvedCitation:
    response.headers.update(PRIVATE)
    with db.begin():
        row, trace, evidence = verification_record(db, workspace_id, user, run_id)
        if evidence_id not in evidence:
            raise ApplicationError(404, "citation_not_found", "The assessed source is unavailable.")
        return resolve(
            db,
            workspace_id,
            row.conversation_id,
            trace.message_id,
            evidence_id,
            assessed_run=run_id,
        )


@router.get("/research/documents")
def document_choices(
    workspace_id: UUID,
    request: Request,
    db: DatabaseSession,
    user: CurrentUser,
    response: Response,
    page: Page = 1,
    strategy: Annotated[str | None, Query(pattern="^(fixed|structure)$")] = None,
):
    response.headers.update(PRIVATE)
    settings = request.app.state.settings
    config = configure(settings, SearchRequest(question="Scope", strategy=strategy))
    with db.begin():
        require_access(db, workspace_id, user, Permission.RESEARCH_QUERY)
        eligible = eligible_sets(workspace_id, config, []).subquery()
        items = db.execute(
            select(Document.id, Document.name, eligible.c.set_id)
            .outerjoin(eligible, eligible.c.document_id == Document.id)
            .where(
                Document.workspace_id == workspace_id,
                Document.storage_status == StorageStatus.UPLOADED,
            )
            .order_by(Document.name, Document.id)
            .offset((page - 1) * 25)
            .limit(26)
        ).all()
        return {
            "items": [
                {"id": row.id, "name": row.name, "indexed": row.set_id is not None}
                for row in items[:25]
            ],
            "page": page,
            "has_next": len(items) > 25,
            "default_verification_mode": settings.grounding_verification_mode,
            "strict_verification_enabled": settings.grounding_allow_strict,
            "generation_enabled": settings.gemini_api_key is not None,
            "max_question_length": settings.retrieval_max_question_length,
            "max_top_k": settings.retrieval_max_top_k,
            "max_hybrid_top_k": min(
                settings.retrieval_max_top_k, settings.retrieval_fusion_candidate_k
            ),
            "default_retrieval_profile": settings.retrieval_default_profile,
        }


@router.post("/search")
async def search(
    workspace_id: UUID,
    request: Request,
    db: DatabaseSession,
    user: CurrentUser,
    body: SearchRequest,
    response: Response,
):
    response.headers.update(PRIVATE)
    with db.begin():
        require_access(db, workspace_id, user, Permission.RESEARCH_QUERY)
    config = configure(request.app.state.settings, body)
    result, metrics = await execution.search(request.app, workspace_id, user, body, config)
    rankings = {item.source.chunk_id: item.ranking for item in result.candidates}
    return {
        "configuration": config.record(),
        "configuration_hash": config.fingerprint,
        "metrics": metrics,
        "chunks": [
            asdict(item)
            | {"cosine_similarity": item.similarity}
            | (asdict(rankings[item.chunk_id]) if config.pipeline else {})
            for item in result.final
        ],
    }


def event(name, data):
    from json import dumps

    return f"event: {name}\ndata: {dumps(jsonable_encoder(data))}\n\n"


def replay(db, workspace, user, identity):
    with db.begin():
        require_access(db, workspace, user, Permission.CONVERSATIONS_MANAGE, write=True)
        return history.turn(db, history.run_for(db, workspace, user, identity, lock=True))


async def events(app, workspace, user, conversation, identity, body, config, strict=False):
    queue = asyncio.Queue(maxsize=16)

    async def emit(name, data):
        await queue.put((name, data))

    task = asyncio.create_task(
        execution.execute(
            app,
            workspace,
            user,
            conversation,
            identity,
            body,
            config,
            emit,
            strict,
        )
    )
    try:
        while True:
            try:
                async with asyncio.timeout(10):
                    name, data = await queue.get()
            except TimeoutError:
                if task.done():
                    yield event(
                        "request_failed",
                        {
                            "run_id": identity,
                            "code": "research_unavailable",
                            "message": history.FAILURES["research_unavailable"],
                        },
                    )
                    break
                yield ": keepalive\n\n"
                continue
            yield event(name, data)
            if name in {"response_completed", "request_failed"}:
                break
    finally:
        if not task.done():
            task.cancel()
        with CancelScope(shield=True):
            with suppress(asyncio.CancelledError, SQLAlchemyError):
                await task
            with suppress(SQLAlchemyError):
                await execution.in_db(app, history.mark_failed, identity, "request_cancelled")


@router.post("/conversations/{conversation_id}/messages")
def question(
    workspace_id: UUID,
    conversation_id: UUID,
    request: Request,
    db: DatabaseSession,
    user: CurrentUser,
    body: QuestionRequest,
):
    settings = request.app.state.settings
    strict = (body.verification_mode or settings.grounding_verification_mode) == "strict"
    config = configure(settings, body)
    identity, fresh = history.start(
        db,
        workspace_id,
        user,
        conversation_id,
        body,
        config,
        settings.llm_request_timeout_seconds
        + settings.retrieval_embedding_timeout_seconds
        + (
            settings.reranker_timeout_seconds
            if config.retrieval_strategy == "hybrid_reranked"
            else 0
        )
        + (settings.nli_timeout_seconds if strict else 0)
        + 60,
        strict,
        settings.grounding_allow_strict,
    )
    if fresh:
        stream = events(
            request.app, workspace_id, user, conversation_id, identity, body, config, strict
        )
    else:
        record = replay(db, workspace_id, user, identity)
        stream = iter([event("request_replayed", record)])
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers=PRIVATE | {"X-Accel-Buffering": "no"},
    )
