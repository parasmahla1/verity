from enum import StrEnum

from app.models.workspaces import Role


class Permission(StrEnum):
    WORKSPACE_READ = "workspace:read"
    WORKSPACE_UPDATE = "workspace:update"
    WORKSPACE_DELETE = "workspace:delete"
    MEMBERS_READ = "members:read"
    MEMBERS_INVITE = "members:invite"
    MEMBERS_UPDATE = "members:update"
    MEMBERS_REMOVE = "members:remove"
    INVITATIONS_REVOKE = "invitations:revoke"


_READ = frozenset({Permission.WORKSPACE_READ, Permission.MEMBERS_READ})
PERMISSIONS = {
    Role.OWNER: frozenset(Permission),
    Role.EDITOR: _READ,
    Role.VIEWER: _READ,
}
