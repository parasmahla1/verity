from datetime import UTC, datetime, timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.workspaces import User
from app.schemas.workspaces import Profile
from app.services.clerk import ClerkIdentity


def sync_profile(db: Session, user: User, identity: ClerkIdentity) -> Profile:
    started_at = datetime.now(UTC)
    if user.profile_synced_at and started_at - user.profile_synced_at < timedelta(minutes=15):
        return Profile.model_validate(user)

    provider = identity.get_profile(user.clerk_user_id)
    with db.begin():
        db.execute(
            update(User)
            .where(
                User.id == user.id,
                (User.profile_synced_at.is_(None) | (User.profile_synced_at < started_at)),
            )
            .values(
                email=provider.primary_email(),
                first_name=provider.first_name,
                last_name=provider.last_name,
                image_url=provider.image_url
                if (provider.image_url or "").startswith("https://")
                else None,
                profile_synced_at=started_at,
            )
        )
        db.refresh(user)
        return Profile.model_validate(user)
