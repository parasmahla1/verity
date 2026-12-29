import re
from threading import Lock
from time import monotonic

import httpx2
import jwt
from pydantic import BaseModel, EmailStr, Field, ValidationError

from app.core.config import Settings
from app.core.exceptions import ApplicationError

KEY_TTL = 300
KEY_REFRESH_INTERVAL = 10
SUBJECT = re.compile(r"user_[A-Za-z0-9]{1,123}")
KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def unauthenticated() -> ApplicationError:
    return ApplicationError(401, "unauthenticated", "A valid Clerk session is required.")


def provider_unavailable() -> ApplicationError:
    return ApplicationError(503, "identity_unavailable", "The identity provider is unavailable.")


def normalize_email(email: str) -> str:
    return email.casefold()


class Verification(BaseModel):
    status: str


class EmailAddress(BaseModel):
    id: str
    email_address: EmailStr
    verification: Verification | None = None


class ClerkProfile(BaseModel):
    id: str
    first_name: str | None = Field(default=None, max_length=256)
    last_name: str | None = Field(default=None, max_length=256)
    image_url: str | None = Field(default=None, max_length=2048)
    primary_email_address_id: str | None = None
    email_addresses: list[EmailAddress]
    banned: bool = False
    locked: bool = False

    def verified_emails(self) -> set[str]:
        return {
            normalize_email(address.email_address)
            for address in self.email_addresses
            if address.verification and address.verification.status == "verified"
        }

    def primary_email(self) -> str | None:
        for address in self.email_addresses:
            if address.id == self.primary_email_address_id:
                return normalize_email(address.email_address)
        return None


class ClerkIdentity:
    def __init__(self, settings: Settings, client: httpx2.Client) -> None:
        self.issuer = str(settings.clerk_issuer).rstrip("/") if settings.clerk_issuer else None
        self.secret = settings.clerk_secret_key
        self.audience = settings.clerk_audience
        origins = settings.clerk_authorized_parties or [settings.verity_app_url]
        self.authorized_parties = {str(origin).rstrip("/") for origin in origins}
        self.client = client
        self._keys: dict[str, jwt.PyJWK] = {}
        self._expires_at = 0.0
        self._last_attempt = float("-inf")
        self._lock = Lock()

    def _signing_key(self, key_id: str) -> jwt.PyJWK:
        with self._lock:
            now = monotonic()
            if now < self._expires_at and key_id in self._keys:
                return self._keys[key_id]
            if now - self._last_attempt >= KEY_REFRESH_INTERVAL:
                self._last_attempt = now
                try:
                    response = self.client.get(f"{self.issuer}/.well-known/jwks.json")
                    response.raise_for_status()
                    keys = jwt.PyJWKSet.from_dict(response.json()).keys
                    self._keys = {
                        key.key_id: key
                        for key in keys
                        if key.key_id
                        and key.algorithm_name == "RS256"
                        and key.key_type == "RSA"
                        and key.public_key_use in (None, "sig")
                    }
                    self._expires_at = monotonic() + KEY_TTL
                except (httpx2.HTTPError, jwt.PyJWTError, ValueError, TypeError, AttributeError):
                    raise unauthenticated() from None
            if monotonic() >= self._expires_at or key_id not in self._keys:
                raise unauthenticated()
            return self._keys[key_id]

    def verify(self, token: str) -> str:
        if not self.issuer or len(token) > 8192:
            raise unauthenticated()
        try:
            header = jwt.get_unverified_header(token)
            key_id = header.get("kid")
            if (
                header.get("alg") != "RS256"
                or not isinstance(key_id, str)
                or not KEY_ID.fullmatch(key_id)
            ):
                raise unauthenticated()
            claims = jwt.decode(
                token,
                key=self._signing_key(key_id),
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.audience,
                options={"require": ["iss", "sub", "sid", "exp", "iat", "nbf", "azp"]},
            )
            if (
                not SUBJECT.fullmatch(claims["sub"])
                or not isinstance(claims["sid"], str)
                or not claims["sid"].startswith("sess_")
                or not isinstance(claims["azp"], str)
                or claims["azp"] not in self.authorized_parties
                or claims.get("sts") not in (None, "active")
                or any(type(claims[key]) is not int for key in ("iat", "nbf", "exp"))
            ):
                raise unauthenticated()
        except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
            raise unauthenticated() from None
        return claims["sub"]

    def get_profile(self, subject: str) -> ClerkProfile:
        if not self.secret or not SUBJECT.fullmatch(subject):
            raise provider_unavailable()
        try:
            response = self.client.get(
                f"https://api.clerk.com/v1/users/{subject}",
                headers={"Authorization": f"Bearer {self.secret.get_secret_value()}"},
            )
            response.raise_for_status()
            profile = ClerkProfile.model_validate(response.json())
        except (httpx2.HTTPError, ValidationError, ValueError):
            raise provider_unavailable() from None
        if profile.id != subject or profile.banned or profile.locked:
            raise unauthenticated()
        return profile
