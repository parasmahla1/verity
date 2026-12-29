from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.workspaces import User, Workspace, WorkspaceInvitation, WorkspaceMember


def membership(db: Session, workspace_id: UUID, user_id: UUID) -> WorkspaceMember | None:
    return db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id
        )
    )


def accessible_workspace(
    db: Session, workspace_id: UUID, user_id: UUID, *, write: bool
) -> Workspace | None:
    return db.scalar(
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(Workspace.id == workspace_id, WorkspaceMember.user_id == user_id)
        .with_for_update(of=Workspace, read=not write)
    )


def list_workspaces(db: Session, user_id: UUID) -> list[tuple[Workspace, str]]:
    return [
        (workspace, role)
        for workspace, role in db.execute(
            select(Workspace, WorkspaceMember.role)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(WorkspaceMember.user_id == user_id)
            .order_by(Workspace.created_at.desc(), Workspace.id)
        )
    ]


def list_members(db: Session, workspace_id: UUID) -> list[tuple[WorkspaceMember, User]]:
    return [
        (member, user)
        for member, user in db.execute(
            select(WorkspaceMember, User)
            .join(User, User.id == WorkspaceMember.user_id)
            .where(WorkspaceMember.workspace_id == workspace_id)
            .order_by(WorkspaceMember.joined_at, WorkspaceMember.id)
        )
    ]


def find_member(
    db: Session, workspace_id: UUID, member_id: UUID
) -> tuple[WorkspaceMember, User] | None:
    row = db.execute(
        select(WorkspaceMember, User)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.id == member_id)
    ).one_or_none()
    return (row[0], row[1]) if row else None


def list_invitations(db: Session, workspace_id: UUID) -> list[WorkspaceInvitation]:
    return list(
        db.scalars(
            select(WorkspaceInvitation)
            .where(WorkspaceInvitation.workspace_id == workspace_id)
            .order_by(WorkspaceInvitation.created_at.desc(), WorkspaceInvitation.id)
        )
    )


def find_invitation(
    db: Session, workspace_id: UUID, invitation_id: UUID
) -> WorkspaceInvitation | None:
    return db.scalar(
        select(WorkspaceInvitation).where(
            WorkspaceInvitation.workspace_id == workspace_id,
            WorkspaceInvitation.id == invitation_id,
        )
    )
