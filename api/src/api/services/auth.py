import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import bcrypt
from fastapi import Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import bindparam, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from api.config import settings
from api.models.user import Credential, User

# Session lifetime is operator-tunable via `session_max_age_seconds`; it drives
# both the DB credential expiry and the cookie max-age so the two never diverge.
SESSION_TTL = timedelta(seconds=settings.session_max_age_seconds)

SESSION_COOKIE = "session"


def set_session_cookie(response: Response, token: str) -> None:
    """Set the session cookie with the standard hardened flags. Shared by every
    path that establishes a session (local login, setup, OIDC, LDAP)."""
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_max_age_seconds,
    )


# Personal Access Tokens: a machine-caller credential presented as a bearer
# token. Format mirrors the agent bootstrap token (`dh_boot_...`): a scanning
# prefix plus a high-entropy random body. Unlike sessions (stored raw), a PAT is
# stored only as a SHA-256 digest — a fast hash is the right choice for a
# 256-bit-random secret (no brute-force surface) and, being deterministic, lets
# us look the credential up by the hash of a presented token.
PAT_PREFIX = "dh_pat_"


def generate_pat() -> str:
    return f"{PAT_PREFIX}{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# What bcrypt hashes. It refuses more, rather than ignoring the rest.
MAX_PASSWORD_BYTES = 72


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(plain: str, hashed: str) -> bool:
    password = plain.encode()
    # Nothing longer was ever stored, so nothing longer can match.
    return len(password) <= MAX_PASSWORD_BYTES and bcrypt.checkpw(password, hashed.encode())


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    result = await db.execute(select(User).where(User.email == email))
    return result.scalar_one_or_none()


async def authenticate_password(db: AsyncSession, email: str, password: str) -> User | None:
    """Resolve a username/password submission to a user, or None.

    Local-first: a user that holds a local password is always verified against it
    — so the break-glass admin logs in even when the IdP/LDAP is unreachable. Only
    when there is no matching local password do we fall back to an LDAP bind (for
    federated or not-yet-provisioned accounts). OIDC is a separate redirect flow.
    """
    user = await get_user_by_email(db, email)
    if user is not None and user.password_hash is not None:
        # bcrypt takes a few hundred milliseconds; off the event loop, it holds up
        # only this request.
        if user.is_active and await run_in_threadpool(
            verify_password, password, user.password_hash
        ):
            return user
        return None
    if settings.ldap_enabled:
        from api.services.ldap import authenticate_ldap

        return await authenticate_ldap(db, email, password)
    return None


async def create_session(db: AsyncSession, user_id: uuid.UUID) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(tz=UTC) + SESSION_TTL
    cred = Credential(user_id=user_id, kind="session", token=token, expires_at=expires_at)
    db.add(cred)
    await db.commit()
    return token


async def get_session_user(db: AsyncSession, token: str) -> User | None:
    cred = await get_session_credential(db, token)
    return cred.user if cred is not None else None


async def get_session_credential(db: AsyncSession, token: str) -> Credential | None:
    """The unexpired session credential ``token`` names, with its user loaded."""
    now = datetime.now(tz=UTC)
    result = await db.execute(
        select(Credential)
        # joinedload, not selectinload: this resolves exactly one credential, so the
        # second SELECT selectinload always emits is a round trip per authenticated
        # request bought for nothing. Measured: the auth+DB preamble is ~12.5ms of a
        # 17.4ms request, and this is one of its four round trips.
        .options(joinedload(Credential.user))
        .where(
            Credential.token == token,
            Credential.kind == "session",
            (Credential.expires_at == None) | (Credential.expires_at > now),  # noqa: E711
        )
    )
    return result.scalar_one_or_none()


# Built once, like the other statements on a statement's path: building the query
# object on every call cost more API CPU than running it.
_PAT_CREDENTIAL = (
    select(Credential)
    # joinedload for the same reason as get_session_user: one credential, so the
    # extra SELECT is pure cost on the hottest path in the API.
    .options(joinedload(Credential.user), joinedload(Credential.on_behalf_of))
    .where(
        Credential.token_hash == bindparam("token_hash"),
        Credential.kind == "pat",
        (Credential.expires_at == None) | (Credential.expires_at > bindparam("now")),  # noqa: E711
    )
)


async def get_pat_credential(db: AsyncSession, token: str) -> Credential | None:
    """Resolve a presented PAT bearer token to its credential, or None.

    Parallels ``get_session_user`` but matches ``kind == "pat"`` against the
    SHA-256 hash of the token, so PATs and session cookies never cross-resolve.
    Rejects an expired token or one whose owning account is disabled, and a
    delegated token (``on_behalf_of_id``, the assistant's) whose person is
    disabled: it acts for both, so either one being switched off stops it.
    """
    if not token.startswith(PAT_PREFIX):
        return None
    result = await db.execute(
        _PAT_CREDENTIAL, {"token_hash": hash_token(token), "now": datetime.now(tz=UTC)}
    )
    cred = result.scalar_one_or_none()
    if cred is None:
        return None
    if cred.user is None or not cred.user.is_active:
        return None
    if cred.on_behalf_of_id is not None and (
        cred.on_behalf_of is None or not cred.on_behalf_of.is_active
    ):
        return None
    return cred


async def get_pat_user(db: AsyncSession, token: str) -> User | None:
    """Resolve a presented PAT bearer token to its user, or None.

    See :func:`get_pat_credential` for what is refused.
    """
    cred = await get_pat_credential(db, token)
    return cred.user if cred is not None else None


async def delete_session(db: AsyncSession, token: str) -> None:
    result = await db.execute(
        select(Credential).where(Credential.token == token, Credential.kind == "session")
    )
    cred = result.scalar_one_or_none()
    if cred:
        await db.delete(cred)
        await db.commit()
