from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import ApplicationError
from app.core.permissions import PERMISSIONS, Permission
from app.models.workspaces import Role, User, Workspace, WorkspaceMember
from app.repositories import workspaces as repo
from app.repositories.documents import has_documents
from app.schemas.workspaces import MemberView, Profile, WorkspaceCreate, WorkspaceView


@dataclass(frozen=True)
class WorkspaceAccess:
    workspace: Workspace
    member: WorkspaceMember


def require_access(
    db: Session, workspace_id: UUID, user: User, permission: Permission, *, write: bool = False
) -> WorkspaceAccess:
    workspace = repo.accessible_workspace(db, workspace_id, user.id, write=write)
    if workspace is None:
        raise ApplicationError(404, "workspace_not_found", "Workspace not found.")
    # Membership may have changed while waiting for the workspace lock.
    member = repo.membership(db, workspace_id, user.id)
    if member is None:
        raise ApplicationError(404, "workspace_not_found", "Workspace not found.")
    if permission not in PERMISSIONS[Role(member.role)]:
        raise ApplicationError(403, "permission_denied", "Your workspace role cannot do this.")
    return WorkspaceAccess(workspace, member)


def workspace_view(workspace: Workspace, role: str) -> WorkspaceView:
    return WorkspaceView(
        id=workspace.id,
        name=workspace.name,
        description=workspace.description,
        created_at=workspace.created_at,
        updated_at=workspace.updated_at,
        role=Role(role),
    )


def member_view(member: WorkspaceMember, user: User) -> MemberView:
    return MemberView(
        id=member.id,
        role=Role(member.role),
        joined_at=member.joined_at,
        user=Profile.model_validate(user),
    )


def create_workspace(db: Session, user: User, data: WorkspaceCreate) -> WorkspaceView:
    workspace = Workspace(name=data.name, description=data.description or None, created_by=user.id)
    db.add(workspace)
    db.flush()
    db.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role=Role.OWNER))
    return workspace_view(workspace, Role.OWNER)


def require_non_owner(member: WorkspaceMember) -> None:
    if member.role == Role.OWNER:
        raise ApplicationError(409, "owner_required", "The workspace owner must remain an owner.")


def require_member(
    db: Session, workspace_id: UUID, member_id: UUID
) -> tuple[WorkspaceMember, User]:
    pair = repo.find_member(db, workspace_id, member_id)
    if pair is None:
        raise ApplicationError(404, "member_not_found", "Workspace member not found.")
    return pair


def delete_workspace(db: Session, workspace_id: UUID, user: User) -> None:
    with db.begin():
        access = require_access(db, workspace_id, user, Permission.WORKSPACE_DELETE, write=True)
        if has_documents(db, workspace_id):
            raise ApplicationError(
                409,
                "workspace_has_documents",
                "Remove all documents and resolve outstanding storage operations "
                "before deleting this workspace.",
            )
        db.delete(access.workspace)
