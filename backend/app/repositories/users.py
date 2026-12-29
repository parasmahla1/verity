from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.workspaces import User


def get_or_create_user(db: Session, subject: str) -> User:
    lookup = select(User).where(User.clerk_user_id == subject)
    user = db.scalar(lookup)
    if user is None:
        db.execute(
            insert(User)
            .values(clerk_user_id=subject)
            .on_conflict_do_nothing(index_elements=[User.clerk_user_id])
        )
        user = db.scalars(lookup).one()
    return user
