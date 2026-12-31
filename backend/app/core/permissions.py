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
    RESEARCH_QUERY = "research:query"
    CONVERSATIONS_MANAGE = "conversations:manage"
    DOCUMENTS_READ = "documents:read"
    DOCUMENTS_UPLOAD = "documents:upload"
    DOCUMENTS_UPDATE = "documents:update"
    DOCUMENTS_REPROCESS = "documents:reprocess"
    DOCUMENTS_DELETE = "documents:delete"
    DOCUMENTS_DOWNLOAD = "documents:download"


_READ = frozenset(
    {
        Permission.WORKSPACE_READ,
        Permission.MEMBERS_READ,
        Permission.DOCUMENTS_READ,
        Permission.RESEARCH_QUERY,
        Permission.CONVERSATIONS_MANAGE,
        Permission.DOCUMENTS_DOWNLOAD,
    }
)
PERMISSIONS = {
    Role.OWNER: frozenset(Permission),
    Role.EDITOR: _READ
    | {
        Permission.DOCUMENTS_UPLOAD,
        Permission.DOCUMENTS_UPDATE,
        Permission.DOCUMENTS_DELETE,
        Permission.DOCUMENTS_REPROCESS,
    },
    Role.VIEWER: _READ,
}
