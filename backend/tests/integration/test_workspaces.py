from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from threading import Barrier
from uuid import UUID

import pytest
from fastapi import Header
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.auth import authenticate, get_identity
from app.main import create_app
from app.models.workspaces import User, Workspace, WorkspaceInvitation, WorkspaceMember
from app.services.clerk import ClerkProfile

pytestmark = pytest.mark.integration
PREFIX = "/api/v1"


class Profiles:
    def __init__(self):
        self.calls = []
        self.unverified = set()

    def get_profile(self, subject):
        self.calls.append(subject)
        return ClerkProfile.model_validate(
            {
                "id": subject,
                "first_name": subject,
                "primary_email_address_id": "email_one",
                "email_addresses": [
                    {
                        "id": "email_one",
                        "email_address": f"{subject.removeprefix('user_')}@example.org",
                        "verification": {
                            "status": "unverified" if subject in self.unverified else "verified"
                        },
                    }
                ],
            }
        )


@pytest.fixture
def api(settings, database):
    url, _ = database
    app = create_app(type(settings)(_env_file=None, app_env="test", database_url=url))
    provider = Profiles()

    def subject(x_test_subject: str = Header()):
        return x_test_subject

    app.dependency_overrides[authenticate] = subject
    app.dependency_overrides[get_identity] = lambda: provider
    with TestClient(app) as client:
        yield client, provider


def call(api, method, path, user="owner", **options):
    client, _ = api
    return client.request(
        method, f"{PREFIX}{path}", headers={"X-Test-Subject": f"user_{user}"}, **options
    )


def create(api, user="owner", name="Evidence"):
    response = call(api, "POST", "/workspaces", user=user, json={"name": name})
    assert response.status_code == 201, response.text
    assert response.json()["role"] == "owner"
    return f"/workspaces/{response.json()['id']}"


def invite(api, path, user="editor", role="editor"):
    response = call(
        api, "POST", f"{path}/invitations", json={"email": f"{user}@example.org", "role": role}
    )
    assert response.status_code == 201, response.text
    return response.json(), response.json()["link"].split("#", 1)[1]


def accept(api, token, user="editor"):
    return call(api, "POST", "/invitations/accept", user=user, json={"token": token})


def test_provisioning_is_idempotent_under_concurrency(api, database):
    barrier = Barrier(4)

    def request():
        barrier.wait(timeout=5)
        response = call(api, "GET", "/me", user="alice")
        assert response.status_code == 200, response.text
        assert response.json()["email"] == "alice@example.org"
        assert "clerk_user_id" not in response.json()
        return response.json()["id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert len({f.result(timeout=10) for f in [pool.submit(request) for _ in range(4)]}) == 1
    with Session(database[1]) as db:
        assert len(list(db.scalars(select(User)))) == 1
    before = len(api[1].calls)
    assert call(api, "GET", "/me", user="alice").status_code == 200
    assert len(api[1].calls) == before


def test_workspace_lifecycle_and_database_ownership(api, database):
    path = create(api)
    workspace_id = UUID(path.rsplit("/", 1)[1])
    with Session(database[1]) as db:
        workspace = db.get(Workspace, workspace_id)
        owner = db.scalars(
            select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id)
        ).one()
        assert owner.user_id == workspace.created_by and owner.role == "owner"
        assert workspace.created_at.tzinfo
        other = User(clerk_user_id="user_other")
        db.add(other)
        db.flush()
        db.add(WorkspaceMember(workspace_id=workspace_id, user_id=other.id, role="owner"))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    assert call(api, "GET", path).json()["name"] == "Evidence"
    response = call(api, "PATCH", path, json={"name": "Updated", "description": "Research"})
    assert response.status_code == 200 and response.json()["description"] == "Research"
    for invalid in ({"created_by": str(workspace_id)}, {"name": ""}, {"name": None}, {}):
        assert call(api, "PATCH", path, json=invalid).status_code == 422
    assert call(api, "PATCH", path, json={"description": None}).json()["description"] is None
    owner_id = call(api, "GET", path + "/members").json()[0]["id"]
    assert call(api, "DELETE", f"{path}/members/{owner_id}").status_code == 409
    assert (
        call(api, "PATCH", f"{path}/members/{owner_id}", json={"role": "viewer"}).status_code == 409
    )
    assert call(api, "POST", path + "/leave").status_code == 409
    invite(api, path)
    assert call(api, "DELETE", path).status_code == 204
    assert call(api, "GET", path).status_code == 404
    with Session(database[1]) as db:
        assert db.scalar(select(WorkspaceMember)) is None
        assert db.scalar(select(WorkspaceInvitation)) is None


def test_owner_creation_rolls_back_if_membership_write_fails(api, database):
    engine = database[1]
    with engine.begin() as db:
        db.execute(
            text(
                "ALTER TABLE workspace_members ADD CONSTRAINT test_reject_owner "
                "CHECK (role <> 'owner')"
            )
        )
    try:
        response = call(api, "POST", "/workspaces", json={"name": "Must roll back"})
        assert response.status_code == 409
        assert "test_reject_owner" not in response.text
        assert call(api, "GET", "/workspaces").json() == []
    finally:
        with engine.begin() as db:
            db.execute(text("ALTER TABLE workspace_members DROP CONSTRAINT test_reject_owner"))


def test_permissions_and_cross_workspace_ids(api):
    first = create(api)
    second = create(api, user="other", name="Private")
    _, editor_token = invite(api, first, "editor", "editor")
    _, viewer_token = invite(api, first, "viewer", "viewer")
    assert accept(api, editor_token, "editor").status_code == 200
    assert accept(api, viewer_token, "viewer").status_code == 200
    owner_id = call(api, "GET", first + "/members").json()[0]["id"]
    second_owner_id = call(api, "GET", second + "/members", user="other").json()[0]["id"]
    other_invite = call(
        api,
        "POST",
        second + "/invitations",
        user="other",
        json={"email": "out@example.org", "role": "viewer"},
    ).json()["id"]

    for user in ("editor", "viewer"):
        assert call(api, "GET", first, user).json()["role"] == user
        assert len(call(api, "GET", first + "/members", user).json()) == 3
        assert [row["name"] for row in call(api, "GET", "/workspaces", user).json()] == ["Evidence"]
        assert call(api, "GET", second, user).status_code == 404
        assert call(api, "GET", second + "/members", user).status_code == 404
        assert call(api, "DELETE", second, user).status_code == 404
        assert call(api, "DELETE", first, user).status_code == 403
        assert call(api, "PATCH", first, user, json={"name": "Forbidden"}).status_code == 403
        assert (
            call(
                api,
                "POST",
                first + "/invitations",
                user,
                json={"email": "out@example.org", "role": "viewer"},
            ).status_code
            == 403
        )
        assert call(api, "GET", first + "/invitations", user).status_code == 403
        assert (
            call(
                api, "PATCH", f"{first}/members/{owner_id}", user, json={"role": "viewer"}
            ).status_code
            == 403
        )
        assert call(api, "DELETE", f"{first}/invitations/{other_invite}", user).status_code == 403

    assert (
        call(
            api, "PATCH", f"{first}/members/{second_owner_id}", json={"role": "viewer"}
        ).status_code
        == 404
    )
    assert call(api, "DELETE", f"{first}/members/{second_owner_id}").status_code == 404
    assert call(api, "DELETE", f"{first}/invitations/{other_invite}").status_code == 404
    members = call(api, "GET", first + "/members").json()
    editor_id = next(item["id"] for item in members if item["role"] == "editor")
    assert (
        call(api, "PATCH", f"{first}/members/{editor_id}", json={"role": "owner"}).status_code
        == 422
    )
    assert (
        call(api, "PATCH", f"{first}/members/{editor_id}", json={"role": "viewer"}).json()["role"]
        == "viewer"
    )
    assert call(api, "DELETE", f"{first}/members/{editor_id}").status_code == 204
    assert call(api, "GET", first, "editor").status_code == 404
    assert call(api, "POST", first + "/leave", "viewer").status_code == 204
    assert call(api, "GET", first, "viewer").status_code == 404


def test_invitation_lifecycle_and_identity(api, database, capsys):
    path = create(api)
    item, raw = invite(api, path)
    assert len(raw) == 43 and item["status"] == "pending"
    with Session(database[1]) as db:
        invite_row = db.get(WorkspaceInvitation, UUID(item["id"]))
        assert (
            invite_row.token_hash == sha256(raw.encode()).hexdigest()
            and invite_row.token_hash != raw
        )
    assert "link" not in call(api, "GET", path + "/invitations").json()[0]
    assert raw not in call(api, "GET", path + "/invitations").text
    assert (
        call(
            api,
            "POST",
            path + "/invitations",
            json={"email": "EDITOR@EXAMPLE.ORG", "role": "viewer"},
        ).status_code
        == 409
    )
    assert accept(api, raw, "wrong").json()["error"]["code"] == "invitation_email_mismatch"
    api[1].unverified.add("user_editor")
    assert accept(api, raw).status_code == 403
    api[1].unverified.clear()
    assert accept(api, raw).json()["role"] == "editor"
    assert accept(api, raw).json()["error"]["code"] == "invitation_used"
    _, existing = invite(api, path, "editor", "viewer")
    assert accept(api, existing).json()["role"] == "editor"

    expired, expired_token = invite(api, path, "expired", "viewer")
    with database[1].begin() as db:
        db.execute(
            update(WorkspaceInvitation)
            .where(WorkspaceInvitation.id == UUID(expired["id"]))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert accept(api, expired_token, "expired").json()["error"]["code"] == "invitation_expired"
    renewed, _ = invite(api, path, "expired", "viewer")
    assert expired["id"] != renewed["id"]
    revoked, revoked_token = invite(api, path, "revoked", "viewer")
    assert call(api, "DELETE", f"{path}/invitations/{revoked['id']}").status_code == 204
    assert accept(api, revoked_token, "revoked").json()["error"]["code"] == "invitation_revoked"
    assert accept(api, token_urlsafe(32)).status_code == 404
    assert accept(api, "bad token").status_code == 422
    assert raw not in capsys.readouterr().err


def test_concurrent_acceptance_has_one_winner(api):
    path = create(api)
    _, raw = invite(api, path)
    barrier = Barrier(2)

    def request():
        barrier.wait(timeout=5)
        return accept(api, raw).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(f.result(timeout=10) for f in [pool.submit(request) for _ in range(2)]) == [
            200,
            409,
        ]
    assert [row["role"] for row in call(api, "GET", path + "/members").json()].count("editor") == 1
