import json
from datetime import UTC, datetime
from typing import Annotated

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.auth import authenticate, get_identity
from app.core.config import Settings
from app.main import create_app
from app.services import clerk

ISSUER = "https://verity.clerk.accounts.dev"
ORIGIN = "http://localhost:3000"


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk(key, kid="one"):
    return {
        **json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())),
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
    }


def token(key, claims=None, kid="one"):
    now = int(datetime.now(UTC).timestamp())
    return jwt.encode(
        {
            "iss": ISSUER,
            "sub": "user_alice",
            "sid": "sess_one",
            "azp": ORIGIN,
            "aud": "verity",
            "exp": now + 60,
            "iat": now,
            "nbf": now,
            **(claims or {}),
        },
        key,
        algorithm="RS256",
        headers={"kid": kid, "jku": "https://ignore.example/jwks"},
    )


@pytest.fixture
def configured(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "clerk_issuer": ISSUER,
            "clerk_secret_key": SecretStr("test-only"),
            "clerk_audience": "verity",
        }
    )


def test_authentication_verifies_session_and_ignores_discovery_headers(configured, key):
    requests = []

    def response(request):
        requests.append(str(request.url))
        return httpx2.Response(200, json={"keys": [jwk(key)]})

    with httpx2.Client(transport=httpx2.MockTransport(response)) as http:
        identity = clerk.ClerkIdentity(configured, http)
        app = create_app(configured)
        app.dependency_overrides[get_identity] = lambda: identity

        @app.get("/identity-test")
        def permission(subject: Annotated[str, Depends(authenticate)]):
            return {"subject": subject}

        with TestClient(app) as client:
            assert client.get("/api/v1/me").status_code == 401
            for _ in range(2):
                signed = client.get(
                    "/identity-test", headers={"Authorization": f"Bearer {token(key)}"}
                )
                assert signed.status_code == 200 and signed.json() == {"subject": "user_alice"}
            for header in ("Bearer nonsense", "Basic abc"):
                rejected = client.get("/api/v1/me", headers={"Authorization": header})
                assert rejected.status_code == 401
                assert rejected.headers["WWW-Authenticate"] == "Bearer"
    assert requests == [f"{ISSUER}/.well-known/jwks.json"]


@pytest.mark.parametrize(
    "invalid",
    [
        {"iss": "https://other.example"},
        {"aud": "other"},
        {"aud": None},
        {"azp": "https://other.example"},
        {"azp": None},
        {"exp": 1},
        {"iat": 9_000_000_000},
        {"nbf": 9_000_000_000},
        {"sts": "pending"},
        {"sid": "not-a-session"},
    ],
)
def test_invalid_token_claims_are_rejected(configured, key, invalid):
    with (
        httpx2.Client(
            transport=httpx2.MockTransport(
                lambda _: httpx2.Response(200, json={"keys": [jwk(key)]})
            )
        ) as http,
        pytest.raises(clerk.ApplicationError) as error,
    ):
        clerk.ClerkIdentity(configured, http).verify(token(key, invalid))
    assert error.value.status == 401


def test_rotation_wrong_signature_and_disallowed_algorithms(configured, key, monkeypatch):
    rotated = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_keys = [jwk(key)]
    requests = []
    now = 100.0

    def response(request):
        requests.append(request)
        return httpx2.Response(200, json={"keys": public_keys})

    monkeypatch.setattr(clerk, "monotonic", lambda: now)
    with httpx2.Client(transport=httpx2.MockTransport(response)) as http:
        identity = clerk.ClerkIdentity(configured, http)
        assert identity.verify(token(key)) == "user_alice"
        for invalid in (
            token(rotated),
            token(rotated, kid="unknown"),
            jwt.encode({"sub": "user_alice"}, "", algorithm="none", headers={"kid": "one"}),
        ):
            with pytest.raises(clerk.ApplicationError) as error:
                identity.verify(invalid)
            assert error.value.status == 401
        assert len(requests) == 1
        public_keys[:] = [jwk(rotated, "two")]
        now += clerk.KEY_REFRESH_INTERVAL
        assert identity.verify(token(rotated, kid="two")) == "user_alice"
        assert len(requests) == 2
        with pytest.raises(clerk.ApplicationError):
            identity.verify(token(key))


def test_profile_uses_only_verified_provider_email_addresses(configured):
    def response(request):
        assert str(request.url) == "https://api.clerk.com/v1/users/user_alice"
        assert request.headers["Authorization"] == "Bearer test-only"
        return httpx2.Response(
            200,
            json={
                "id": "user_alice",
                "primary_email_address_id": "primary",
                "email_addresses": [
                    {
                        "id": "primary",
                        "email_address": "Alice@example.org",
                        "verification": {"status": "unverified"},
                    },
                    {
                        "id": "secondary",
                        "email_address": "Other@EXAMPLE.org",
                        "verification": {"status": "verified"},
                    },
                ],
            },
        )

    with httpx2.Client(transport=httpx2.MockTransport(response)) as http:
        profile = clerk.ClerkIdentity(configured, http).get_profile("user_alice")
        assert profile.primary_email() == "alice@example.org"
        assert profile.verified_emails() == {"other@example.org"}


def test_unconfigured_service_keeps_protected_routes_closed(settings, key):
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token(key)}"})
        assert response.status_code == 401
        assert response.headers["Cache-Control"] == "private, no-store"
        assert client.get("/api/v1/health/live").status_code == 200
