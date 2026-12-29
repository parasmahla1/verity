from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ApplicationError
from app.models.workspaces import (
    InvitationStatus,
    User,
    Workspace,
    WorkspaceInvitation,
    WorkspaceMember,
)
from app.repositories import workspaces as repo
from app.schemas.workspaces import (
    InvitationCreate,
    InvitationCreated,
    InvitationView,
    WorkspaceView,
)
from app.services.clerk import ClerkIdentity, normalize_email
from app.services.workspaces import workspace_view


def token_digest(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def invitation_status(invitation: WorkspaceInvitation, now: datetime) -> InvitationStatus:
    if invitation.status == InvitationStatus.PENDING and invitation.expires_at <= now:
        return InvitationStatus.EXPIRED
    return InvitationStatus(invitation.status)


def invitation_view(invitation: WorkspaceInvitation, now: datetime) -> InvitationView:
    return InvitationView(
        id=invitation.id,
        email=invitation.email,
        role=invitation.role,
        status=invitation_status(invitation, now),
        expires_at=invitation.expires_at,
        created_at=invitation.created_at,
    )


def create_invitation(
    db: Session, workspace_id: UUID, user: User, data: InvitationCreate, settings: Settings
) -> InvitationCreated:
    now = datetime.now(UTC)
    email = normalize_email(data.email)
    pending = (
        WorkspaceInvitation.workspace_id == workspace_id,
        WorkspaceInvitation.email == email,
        WorkspaceInvitation.status == InvitationStatus.PENDING,
    )
    db.execute(
        update(WorkspaceInvitation)
        .where(*pending, WorkspaceInvitation.expires_at <= now)
        .values(status=InvitationStatus.EXPIRED)
    )
    if db.scalar(select(WorkspaceInvitation.id).where(*pending)) is not None:
        raise ApplicationError(409, "invitation_exists", "A pending invitation already exists.")
    token = token_urlsafe(32)
    invitation = WorkspaceInvitation(
        workspace_id=workspace_id,
        invited_by=user.id,
        email=email,
        role=data.role,
        token_hash=token_digest(token),
        status=InvitationStatus.PENDING,
        expires_at=now + timedelta(days=settings.invitation_expiration_days),
    )
    db.add(invitation)
    db.flush()
    origin = str(settings.verity_app_url).rstrip("/")
    return InvitationCreated(
        **invitation_view(invitation, now).model_dump(), link=f"{origin}/invitations/accept#{token}"
    )


def require_pending(invitation: WorkspaceInvitation | None, now: datetime) -> WorkspaceInvitation:
    if invitation is None:
        raise ApplicationError(404, "invitation_not_found", "Invitation not found.")
    status = invitation_status(invitation, now)
    if status == InvitationStatus.EXPIRED:
        raise ApplicationError(410, "invitation_expired", "This invitation has expired.")
    if status == InvitationStatus.REVOKED:
        raise ApplicationError(410, "invitation_revoked", "This invitation was revoked.")
    if status == InvitationStatus.ACCEPTED:
        raise ApplicationError(409, "invitation_used", "This invitation has already been used.")
    return invitation


def accept_invitation(
    db: Session, token: str, user: User, identity: ClerkIdentity
) -> WorkspaceView:
    digest = token_digest(token)
    lookup = select(WorkspaceInvitation).where(WorkspaceInvitation.token_hash == digest)
    with db.begin():
        # Reject unusable links before calling Clerk and avoid network I/O under the workspace lock.
        workspace_id = require_pending(db.scalar(lookup), datetime.now(UTC)).workspace_id
    verified_emails = identity.get_profile(user.clerk_user_id).verified_emails()
    with db.begin():
        # Serialize acceptance with membership changes, revocation, and workspace deletion.
        workspace = db.scalar(
            select(Workspace).where(Workspace.id == workspace_id).with_for_update()
        )
        now = datetime.now(UTC)
        invitation = require_pending(
            db.scalar(
                lookup.where(WorkspaceInvitation.workspace_id == workspace_id).execution_options(
                    populate_existing=True
                )
            ),
            now,
        )
        if workspace is None:
            raise ApplicationError(404, "invitation_not_found", "Invitation not found.")
        if invitation.email not in verified_emails:
            raise ApplicationError(
                403, "invitation_email_mismatch", "Verify the invited email on your Clerk account."
            )
        member = repo.membership(db, workspace_id, user.id)
        if member is None:
            member = WorkspaceMember(
                workspace_id=workspace_id, user_id=user.id, role=invitation.role
            )
            db.add(member)
        invitation.status = InvitationStatus.ACCEPTED
        invitation.accepted_at = now
        invitation.accepted_by = user.id
        return workspace_view(workspace, member.role)
