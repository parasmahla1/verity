from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.db.session import DatabaseSession
from app.models.workspaces import User
from app.repositories.users import get_or_create_user
from app.services.clerk import ClerkIdentity, unauthenticated

bearer = HTTPBearer(auto_error=False, bearerFormat="JWT")


def get_identity(request: Request) -> ClerkIdentity:
    return request.app.state.identity


Identity = Annotated[ClerkIdentity, Depends(get_identity)]


def authenticate(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
    identity: Identity,
) -> str:
    if credentials is None:
        raise unauthenticated()
    return identity.verify(credentials.credentials)


def get_current_user(subject: Annotated[str, Depends(authenticate)], db: DatabaseSession) -> User:
    with db.begin():
        return get_or_create_user(db, subject)


CurrentUser = Annotated[User, Depends(get_current_user)]
