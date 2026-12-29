from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, StringConstraints, model_validator

from app.models.workspaces import InvitationStatus, Role

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
AssignableRole = Literal["editor", "viewer"]
InvitationToken = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkspaceCreate(Input):
    name: Name
    description: Description | None = None


class WorkspaceUpdate(Input):
    name: Name | None = None
    description: Description | None = None

    @model_validator(mode="after")
    def validate_fields(self) -> "WorkspaceUpdate":
        if not self.model_fields_set or ("name" in self.model_fields_set and self.name is None):
            raise ValueError("Supply a name or description. Name cannot be null.")
        return self


class Profile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str | None
    first_name: str | None
    last_name: str | None
    image_url: str | None


class WorkspaceView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    role: Role
    created_at: datetime
    updated_at: datetime


class MemberView(BaseModel):
    id: UUID
    user: Profile
    role: Role
    joined_at: datetime


class RoleChange(Input):
    role: AssignableRole


class InvitationCreate(RoleChange):
    email: EmailStr


class InvitationAccept(Input):
    token: InvitationToken


class InvitationView(BaseModel):
    id: UUID
    email: str
    role: AssignableRole
    status: InvitationStatus
    expires_at: datetime
    created_at: datetime


class InvitationCreated(InvitationView):
    link: str
