from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Request, Response

from app.api.auth import CurrentUser, Identity
from app.core.permissions import Permission
from app.db.session import DatabaseSession
from app.models.workspaces import InvitationStatus
from app.repositories import workspaces as repo
from app.schemas.workspaces import (
    InvitationAccept,
    InvitationCreate,
    InvitationCreated,
    InvitationView,
    MemberView,
    Profile,
    RoleChange,
    WorkspaceCreate,
    WorkspaceUpdate,
    WorkspaceView,
)
from app.services import invitations, users, workspaces

router = APIRouter(tags=["workspaces"])


@router.get("/me", tags=["identity"])
def me(db: DatabaseSession, user: CurrentUser, identity: Identity) -> Profile:
    return users.sync_profile(db, user, identity)


@router.post("/workspaces", status_code=201)
def create(data: WorkspaceCreate, db: DatabaseSession, user: CurrentUser) -> WorkspaceView:
    with db.begin():
        return workspaces.create_workspace(db, user, data)


@router.get("/workspaces")
def list_accessible(db: DatabaseSession, user: CurrentUser) -> list[WorkspaceView]:
    return [workspaces.workspace_view(row, role) for row, role in repo.list_workspaces(db, user.id)]


@router.get("/workspaces/{workspace_id}")
def retrieve(workspace_id: UUID, db: DatabaseSession, user: CurrentUser) -> WorkspaceView:
    access = workspaces.require_access(db, workspace_id, user, Permission.WORKSPACE_READ)
    return workspaces.workspace_view(access.workspace, access.member.role)


@router.patch("/workspaces/{workspace_id}")
def update(
    workspace_id: UUID, data: WorkspaceUpdate, db: DatabaseSession, user: CurrentUser
) -> WorkspaceView:
    with db.begin():
        access = workspaces.require_access(
            db, workspace_id, user, Permission.WORKSPACE_UPDATE, write=True
        )
        for field, value in data.model_dump(exclude_unset=True).items():
            setattr(access.workspace, field, value if field == "name" else value or None)
        db.flush()
        db.refresh(access.workspace)
        return workspaces.workspace_view(access.workspace, access.member.role)


@router.delete("/workspaces/{workspace_id}", status_code=204)
def delete(workspace_id: UUID, db: DatabaseSession, user: CurrentUser) -> Response:
    with db.begin():
        access = workspaces.require_access(
            db, workspace_id, user, Permission.WORKSPACE_DELETE, write=True
        )
        db.delete(access.workspace)
    return Response(status_code=204)


@router.get("/workspaces/{workspace_id}/members")
def list_members(workspace_id: UUID, db: DatabaseSession, user: CurrentUser) -> list[MemberView]:
    workspaces.require_access(db, workspace_id, user, Permission.MEMBERS_READ)
    return [
        workspaces.member_view(member, profile)
        for member, profile in repo.list_members(db, workspace_id)
    ]


@router.patch("/workspaces/{workspace_id}/members/{member_id}")
def change_role(
    workspace_id: UUID, member_id: UUID, data: RoleChange, db: DatabaseSession, user: CurrentUser
) -> MemberView:
    with db.begin():
        workspaces.require_access(db, workspace_id, user, Permission.MEMBERS_UPDATE, write=True)
        member, profile = workspaces.require_member(db, workspace_id, member_id)
        workspaces.require_non_owner(member)
        member.role = data.role
        return workspaces.member_view(member, profile)


@router.delete("/workspaces/{workspace_id}/members/{member_id}", status_code=204)
def remove_member(
    workspace_id: UUID, member_id: UUID, db: DatabaseSession, user: CurrentUser
) -> Response:
    with db.begin():
        workspaces.require_access(db, workspace_id, user, Permission.MEMBERS_REMOVE, write=True)
        member, _ = workspaces.require_member(db, workspace_id, member_id)
        workspaces.require_non_owner(member)
        db.delete(member)
    return Response(status_code=204)


@router.post("/workspaces/{workspace_id}/leave", status_code=204)
def leave(workspace_id: UUID, db: DatabaseSession, user: CurrentUser) -> Response:
    with db.begin():
        access = workspaces.require_access(
            db, workspace_id, user, Permission.WORKSPACE_READ, write=True
        )
        workspaces.require_non_owner(access.member)
        db.delete(access.member)
    return Response(status_code=204)


@router.post("/workspaces/{workspace_id}/invitations", status_code=201)
def invite(
    workspace_id: UUID,
    data: InvitationCreate,
    request: Request,
    db: DatabaseSession,
    user: CurrentUser,
) -> InvitationCreated:
    with db.begin():
        workspaces.require_access(db, workspace_id, user, Permission.MEMBERS_INVITE, write=True)
        return invitations.create_invitation(
            db, workspace_id, user, data, request.app.state.settings
        )


@router.get("/workspaces/{workspace_id}/invitations")
def list_invitations(
    workspace_id: UUID, db: DatabaseSession, user: CurrentUser
) -> list[InvitationView]:
    workspaces.require_access(db, workspace_id, user, Permission.MEMBERS_INVITE)
    now = datetime.now(UTC)
    return [
        invitations.invitation_view(row, now) for row in repo.list_invitations(db, workspace_id)
    ]


@router.delete("/workspaces/{workspace_id}/invitations/{invitation_id}", status_code=204)
def revoke(
    workspace_id: UUID, invitation_id: UUID, db: DatabaseSession, user: CurrentUser
) -> Response:
    with db.begin():
        workspaces.require_access(db, workspace_id, user, Permission.INVITATIONS_REVOKE, write=True)
        invitation = invitations.require_pending(
            repo.find_invitation(db, workspace_id, invitation_id), datetime.now(UTC)
        )
        invitation.status = InvitationStatus.REVOKED
    return Response(status_code=204)


@router.post("/invitations/accept")
def accept(
    data: InvitationAccept, db: DatabaseSession, user: CurrentUser, identity: Identity
) -> WorkspaceView:
    return invitations.accept_invitation(db, data.token, user, identity)
