from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from json import dumps
from uuid import UUID

from sqlalchemy import and_, delete, select
from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.core.permissions import Permission
from app.models.chunks import DocumentChunk
from app.models.documents import Document, StorageStatus
from app.models.research import (
    Candidate,
    Citation,
    Conversation,
    Message,
    RetrievalRun,
    VerificationRun,
)
from app.models.workspaces import User
from app.services.research.citations import quote_offsets
from app.services.research.drafts import DRAFT_VERSION
from app.services.research.generation import PROMPT_VERSION, Answer, Context
from app.services.research.grounding import Grounded
from app.services.research.hybrid import Ranking, RetrievalResult
from app.services.research.retrieval import (
    QuestionRequest,
    RetrievalConfig,
    eligible_sets,
    scope_counts,
)
from app.services.workspaces import require_access

ACTIVE = ("pending", "retrieving", "generating")
NEW_TITLE = "New conversation"
FAILURES = {
    "request_cancelled": "The request was cancelled.",
    "request_expired": "The request was interrupted before it completed.",
    "source_unavailable": "A source was replaced or removed. Ask again to use current sources.",
    "workspace_not_found": "Workspace access changed while the request was running.",
    "conversation_not_found": "The conversation is no longer available.",
    "embedding_busy": "Local query embedding is busy. Try again.",
    "embedding_timeout": "Local query embedding timed out.",
    "embedding_unavailable": "Local query embedding is unavailable.",
    "semantic_retrieval_unavailable": "Semantic search is unavailable.",
    "lexical_retrieval_unavailable": "Keyword search is unavailable.",
    "reranker_busy": "The local reranker is busy. Try again.",
    "reranker_timeout": "Local reranking timed out.",
    "reranker_input_limit": "The full query and passages exceed the reranker limits.",
    "reranker_unavailable": "Install the pinned local reranker model to use this profile.",
    "reranking_failed": "Local reranking could not score the passages.",
    "question_too_long": "The question exceeds the local model input limit.",
    "scope_not_found": "One or more selected documents were not found.",
    "scope_not_indexed": "Some selected documents have not finished the requested indexing.",
    "generation_unconfigured": "Answer generation requires a server-side Gemini API key.",
    "generation_timeout": "Answer generation timed out.",
    "provider_rate_limited": "Gemini is rate limited. Try again later.",
    "provider_unavailable": "Gemini could not generate an answer.",
    "incomplete_response": "Gemini did not return a complete answer.",
    "invalid_response": "Gemini returned an invalid answer.",
    "invalid_citations": "The answer contained invalid source references.",
    "missing_citations": "The answer did not contain usable source references.",
    "research_unavailable": "The research request could not be completed.",
}


def owner(db: Session, workspace: UUID, user: User, conversation: UUID, *, write=False):
    require_access(db, workspace, user, Permission.CONVERSATIONS_MANAGE, write=write)
    query = select(Conversation).where(
        Conversation.workspace_id == workspace,
        Conversation.created_by == user.id,
        Conversation.id == conversation,
    )
    row = db.scalar(query.with_for_update() if write else query)
    if row is None:
        raise ApplicationError(404, "conversation_not_found", "Conversation not found.")
    return row


def stop(row: RetrievalRun, status: str, code: str):
    row.status = status
    row.failure_code = code
    row.completed_at = datetime.now(UTC)


def expire(db: Session, conversation: UUID):
    for row in db.scalars(
        select(RetrievalRun)
        .where(
            RetrievalRun.conversation_id == conversation,
            RetrievalRun.status.in_(ACTIVE),
            RetrievalRun.expires_at <= datetime.now(UTC),
        )
        .with_for_update()
    ):
        stop(row, "failed", "request_expired")


def conversation_view(row: Conversation) -> dict:
    return {
        "id": row.id,
        "title": row.title,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def start(
    db: Session,
    workspace: UUID,
    user: User,
    conversation: UUID,
    body: QuestionRequest,
    config: RetrievalConfig,
    lifetime: int,
    strict: bool = False,
    strict_allowed: bool = True,
):
    with db.begin():
        thread = owner(db, workspace, user, conversation, write=True)
        expire(db, conversation)
        request = body.model_dump(mode="json")
        if body.retrieval_strategy is None:
            # Preserve idempotent replay of pre-hybrid requests.
            request.pop("retrieval_strategy")
        if body.verification_mode is None:
            request.pop("verification_mode")
        request_hash = sha256(dumps(request, sort_keys=True).encode()).hexdigest()
        duplicate = db.scalar(
            select(RetrievalRun).where(
                RetrievalRun.conversation_id == conversation,
                RetrievalRun.request_id == body.request_id,
            )
        )
        if duplicate is not None:
            if duplicate.request_hash != request_hash:
                raise ApplicationError(
                    409,
                    "request_conflict",
                    "The request ID already belongs to a different question.",
                )
            return duplicate.id, False
        if strict and not strict_allowed:
            raise ApplicationError(
                422, "verification_disabled", "Evidence verification is not enabled."
            )

        active = db.scalar(
            select(RetrievalRun.id)
            .where(
                RetrievalRun.conversation_id == conversation,
                RetrievalRun.status.in_(ACTIVE),
            )
            .limit(1)
        )
        if active:
            raise ApplicationError(
                409, "conversation_busy", "A question is already running in this conversation."
            )
        scope_counts(db, workspace, config, body.document_ids)
        if thread.title == NEW_TITLE and not db.scalar(
            select(RetrievalRun.id)
            .where(
                RetrievalRun.conversation_id == conversation,
            )
            .limit(1)
        ):
            thread.title = " ".join(body.question.split())[:100]
        now = datetime.now(UTC)
        thread.updated_at = now
        row = RetrievalRun(
            workspace_id=workspace,
            conversation_id=conversation,
            created_by=user.id,
            request_id=body.request_id,
            request_hash=request_hash,
            status="pending",
            configuration=config.record()
            | {"verification_mode": "strict" if strict else "disabled"},
            configuration_hash=config.fingerprint,
            requested_scope={
                "type": body.scope,
                "document_ids": [str(item) for item in body.document_ids],
            },
            expires_at=now + timedelta(seconds=lifetime),
        )
        db.add(row)
        db.flush()
        db.add(Message(run_id=row.id, role="user", content=body.question))
        return row.id, True


def run_for(db: Session, workspace: UUID, user: User, run_id: UUID, *, lock=False):
    statement = select(RetrievalRun).where(
        RetrievalRun.id == run_id,
        RetrievalRun.workspace_id == workspace,
        RetrievalRun.created_by == user.id,
    )
    row = db.scalar(statement.with_for_update() if lock else statement)
    if row is None:
        raise ApplicationError(404, "conversation_not_found", "Research run not found.")
    return row


def ongoing(row: RetrievalRun):
    if row.status not in ACTIVE or row.expires_at <= datetime.now(UTC):
        raise ApplicationError(
            409, row.failure_code or "request_expired", "This research request has ended."
        )


def lock_sources(db: Session, workspace: UUID, config: RetrievalConfig, ids: list[UUID], pairs):
    referenced = {doc for doc, _ in pairs}
    locked = set(
        db.scalars(
            select(Document.id)
            .where(
                Document.workspace_id == workspace,
                Document.id.in_(referenced | set(ids)),
                Document.storage_status == StorageStatus.UPLOADED,
            )
            .order_by(Document.id)
            .with_for_update()
        )
    )
    if not (referenced | set(ids)) <= locked:
        raise ApplicationError(409, "source_unavailable", FAILURES["source_unavailable"])
    if referenced:
        eligible = eligible_sets(workspace, config, list(referenced)).subquery()
        current = set(db.execute(select(eligible.c.document_id, eligible.c.chunk_set_id)).all())
        if not set(pairs) <= current:
            raise ApplicationError(409, "source_unavailable", FAILURES["source_unavailable"])


def stage(
    db: Session,
    workspace: UUID,
    user: User,
    run_id: UUID,
    config: RetrievalConfig,
    ids: list[UUID],
    context: Context,
    result: RetrievalResult,
    metrics: dict,
    profile: dict | None,
    strict: bool = False,
):
    with db.begin():
        require_access(db, workspace, user, Permission.RESEARCH_QUERY, write=True)
        pairs = [(item.source.document_id, item.source.chunk_set_id) for item in result.candidates]
        lock_sources(db, workspace, config, ids, pairs)
        row = run_for(db, workspace, user, run_id, lock=True)
        ongoing(row)
        row.metrics = metrics
        row.llm_profile = profile
        row.prompt_version = DRAFT_VERSION if strict else PROMPT_VERSION
        row.status = "generating"
        selections = {item.source.chunk_id: item for item in context.selections}
        for rank, item in enumerate(result.candidates, 1):
            selection = selections.get(item.source.chunk_id)
            reason = "outside_final_top_k"
            if (
                config.pipeline
                and config.pipeline.fusion_candidate_k
                and item.ranking.fusion_rank
                and item.ranking.fusion_rank > config.pipeline.fusion_candidate_k
            ):
                reason = "outside_fusion_pool"
            db.add(
                Candidate(
                    run_id=run_id,
                    workspace_id=workspace,
                    rank=rank,
                    document_id=item.source.document_id,
                    parsed_document_id=item.source.parsed_document_id,
                    chunk_set_id=item.source.chunk_set_id,
                    chunk_id=item.source.chunk_id,
                    distance=item.source.distance,
                    ranking=asdict(item.ranking),
                    evidence_id=selection.evidence_id if selection else None,
                    exclusion_reason=selection.exclusion_reason if selection else reason,
                )
            )


def finish(
    db: Session,
    workspace: UUID,
    user: User,
    run_id: UUID,
    config: RetrievalConfig,
    ids: list[UUID],
    answer: Answer,
    metrics: dict,
    profile: dict | None,
    grounding: Grounded | None = None,
):
    with db.begin():
        require_access(db, workspace, user, Permission.RESEARCH_QUERY, write=True)
        pairs = db.execute(
            select(Candidate.document_id, Candidate.chunk_set_id)
            .where(Candidate.run_id == run_id)
            .distinct()
        ).all()
        lock_sources(db, workspace, config, ids, pairs)
        row = run_for(db, workspace, user, run_id, lock=True)
        ongoing(row)
        if (row.configuration.get("verification_mode") == "strict") != (grounding is not None):
            raise ValueError("Answer publication does not match the reserved verification mode.")
        message = Message(
            run_id=run_id,
            role="assistant",
            content=answer.answer,
            answer_status=answer.status,
            limitations=answer.limitations,
        )
        db.add(message)
        db.flush()
        quotes: dict[str, list[str]] = {}
        for item in answer.citations:
            quotes.setdefault(item.evidence_id, []).append(item.quote)
        quoted_chunks = (
            dict(
                db.execute(
                    select(Candidate.evidence_id, DocumentChunk.text)
                    .join(
                        DocumentChunk,
                        and_(
                            DocumentChunk.id == Candidate.chunk_id,
                            DocumentChunk.chunk_set_id == Candidate.chunk_set_id,
                        ),
                    )
                    .where(Candidate.run_id == run_id, Candidate.evidence_id.in_(quotes))
                )
                .tuples()
                .all()
            )
            if quotes
            else {}
        )
        for evidence in answer.evidence_ids:
            supplied = quotes.get(evidence, [])
            start, end = (
                quote_offsets(quoted_chunks[evidence], supplied[0])
                if len(supplied) == 1 and evidence in quoted_chunks
                else None
            ) or (None, None)
            db.add(
                Citation(
                    message_id=message.id,
                    run_id=run_id,
                    evidence_id=evidence,
                    quote_start=start,
                    quote_end=end,
                )
            )
        if grounding is not None:
            record = grounding.record()
            db.add(
                VerificationRun(
                    run_id=run_id,
                    workspace_id=workspace,
                    message_id=message.id,
                    status=grounding.outcome,
                    configuration_hash=record["summary"]["configuration_hash"],
                    record=record,
                )
            )
        row.status = "completed"
        row.metrics = metrics
        row.llm_profile = profile
        row.completed_at = datetime.now(UTC)
        db.flush()
        return turn(db, row)


def mark_failed(db: Session, run_id: UUID, code: str, metrics: dict | None = None):
    with db.begin():
        row = db.scalar(select(RetrievalRun).where(RetrievalRun.id == run_id).with_for_update())
        if row is not None and row.status in ACTIVE:
            stop(row, "cancelled" if code == "request_cancelled" else "failed", code)
            if metrics:
                row.metrics = metrics


def invalidate_source(db: Session, workspace: UUID, document: UUID):
    candidates = select(Candidate.run_id).where(
        Candidate.workspace_id == workspace,
        Candidate.document_id == document,
    )
    runs = list(
        db.scalars(
            select(RetrievalRun)
            .where(
                RetrievalRun.workspace_id == workspace,
                RetrievalRun.id.in_(candidates),
            )
            .order_by(RetrievalRun.id)
            .with_for_update()
        )
    )
    ids = [row.id for row in runs]
    if not ids:
        return
    db.execute(delete(Message).where(Message.run_id.in_(ids), Message.role == "assistant"))
    db.execute(delete(Candidate).where(Candidate.run_id.in_(ids)))
    for row in runs:
        stop(row, "invalidated", "source_unavailable")


def sources(db: Session, row: RetrievalRun, *, message_id: UUID | None = None):
    statement = (
        select(Candidate, DocumentChunk, Document.name)
        .join(
            DocumentChunk,
            and_(
                DocumentChunk.id == Candidate.chunk_id,
                DocumentChunk.chunk_set_id == Candidate.chunk_set_id,
            ),
        )
        .join(
            Document,
            and_(
                Document.id == Candidate.document_id,
                Document.workspace_id == Candidate.workspace_id,
            ),
        )
        .where(
            Candidate.run_id == row.id,
            Candidate.workspace_id == row.workspace_id,
            Document.storage_status == StorageStatus.UPLOADED,
        )
        .order_by(Candidate.rank)
    )
    cited_ids = select(Citation.evidence_id).where(Citation.run_id == row.id)
    if message_id is not None:
        statement = statement.where(Candidate.evidence_id.in_(cited_ids))
    cited = set(db.scalars(cited_ids))
    result = []
    for candidate, chunk, name in db.execute(statement):
        item = {
            "document_id": candidate.document_id,
            "document_name": name,
            "parsed_document_id": candidate.parsed_document_id,
            "chunk_id": chunk.id,
            "chunk_set_id": candidate.chunk_set_id,
            "evidence_id": candidate.evidence_id,
            "rank": candidate.rank,
            "cosine_distance": candidate.distance,
            "cosine_similarity": 1 - candidate.distance if candidate.distance is not None else None,
            "page_start": chunk.page_start,
            "page_end": chunk.page_end,
            "section_path": chunk.section_path,
            "mapping_quality": chunk.mapping_quality,
            "exclusion_reason": candidate.exclusion_reason,
            "cited": candidate.evidence_id in cited,
        }
        if message_id is not None:
            item["message_id"] = message_id
            item["text"] = chunk.text
            item["source_segments"] = chunk.source_segments
        else:
            ranking = candidate.ranking or asdict(
                Ranking(semantic_rank=candidate.rank, final_rank=candidate.rank)
            )
            item.update(ranking)
            item["semantic_score"] = item["cosine_similarity"]
            item["selected_for_context"] = candidate.evidence_id is not None
        result.append(item)
    return result


def turn(db: Session, row: RetrievalRun):
    messages = {
        message.role: message
        for message in db.scalars(
            select(Message).where(
                Message.run_id == row.id,
            )
        )
    }
    status, code = row.status, row.failure_code
    if status in ACTIVE and row.expires_at <= datetime.now(UTC):
        status, code = "failed", "request_expired"
    question, answer = messages.get("user"), messages.get("assistant")
    verification = {"mode": "disabled", "status": "not_verified"}
    if answer and status == "completed" and row.configuration.get("verification_mode") == "strict":
        grounding = db.get(VerificationRun, row.id)
        if grounding is None:
            # A historical or interrupted row cannot silently degrade to the baseline.
            raise ValueError("Strict answer is missing its publication record.")
        verification = grounding.record["summary"]
    return {
        "run_id": row.id,
        "request_id": row.request_id,
        "status": status,
        "question": question.content if question else None,
        "created_at": row.created_at,
        "failure_code": code,
        "failure_message": FAILURES.get(code),
        "answer": {
            "id": answer.id,
            "text": answer.content,
            "status": answer.answer_status,
            "limitations": answer.limitations,
            "verification": verification,
            "citations": sources(db, row, message_id=answer.id),
        }
        if answer and status == "completed"
        else None,
    }
