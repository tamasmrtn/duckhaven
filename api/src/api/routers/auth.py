import uuid

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import settings
from api.deps import get_current_user, get_db, get_session_only_user
from api.models.user import SERVICE_ACCOUNT_PROVIDER, User
from api.schemas.auth import (
    SIGN_IN_BODY_BYTES,
    AuthMethods,
    LoginRequest,
    OidcProviderInfo,
    UpdateMeRequest,
    UserOut,
)
from api.schemas.service_account import PatTokenOut, SelfPatCreateRequest, SelfPatOut
from api.services import pats
from api.services.addresses import peer_address
from api.services.audit import record
from api.services.audit.events import record_rate_limited, record_sign_in, record_sign_in_failed
from api.services.auth import (
    authenticate_password,
    create_session,
    delete_session,
    get_session_credential,
    hash_token,
    set_session_cookie,
)
from api.services.login_limiter import check_attempt
from api.services.rbac import user_permissions

router = APIRouter()
me_router = APIRouter()


async def _user_out_with_permissions(db: AsyncSession, user: User) -> UserOut:
    out = UserOut.model_validate(user)
    out.permissions = sorted(await user_permissions(db, user))
    return out


@router.get("/methods", response_model=AuthMethods)
async def methods() -> AuthMethods:
    """Tell the SPA which login methods to render. Local is always available so
    the break-glass admin can sign in regardless of IdP state."""
    return AuthMethods(
        local=True,
        ldap=settings.ldap_enabled,
        oidc_providers=[
            OidcProviderInfo(id=p.id, label=p.label) for p in settings.effective_oidc_providers()
        ],
    )


@router.post("/login", response_model=UserOut, max_body_size=SIGN_IN_BODY_BYTES)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    """Sign in with email and password, setting the `session` cookie.

    Returns the user with their resolved permissions, so the SPA can render the
    right navigation without a second request. Machine callers should use a
    service-account token on the `Authorization` header instead."""
    try:
        attempt = check_attempt(peer_address(request), body.email)
    except HTTPException:
        await record_rate_limited(db, body.email, method="password")
        raise
    user = await authenticate_password(db, body.email, body.password)
    if user is None:
        await record_sign_in_failed(db, body.email, method="password")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    attempt.succeeded()
    record_sign_in(db, user, method="password", provider=user.auth_provider)
    token = await create_session(db, user.id)
    set_session_cookie(response, token)
    return await _user_out_with_permissions(db, user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    session: str | None = Cookie(default=None, include_in_schema=False),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Sign out: revoke the session server-side and clear the cookie.

    Succeeds whether or not a session was presented -- signing out of nothing is
    not an error."""
    if session:
        cred = await get_session_credential(db, session)
        if cred is not None and cred.user is not None:
            record(
                db,
                "auth.sign_out",
                target_id=cred.user.id,
                target_name=cred.user.email,
                actor=cred.user,
            )
        await delete_session(db, session)
    response.delete_cookie("session")


@me_router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> UserOut:
    """The authenticated caller, with their resolved permissions.

    Resolves either credential, so a service account sees the identity its token
    maps to."""
    return await _user_out_with_permissions(db, user)


# What `null` puts a preference back to, for the columns that store their
# default rather than leaving it null.
_PREFERENCE_DEFAULTS = {"theme": "system"}


@me_router.patch("/me", response_model=UserOut)
async def update_me(
    body: UpdateMeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    """Change the caller's own preferences.

    Only the fields sent change, and `null` puts a preference back to the app's
    default. Covers preferences only: role and active state stay with an
    administrator at `/admin/users/{user_id}`."""
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(user, field, _PREFERENCE_DEFAULTS.get(field) if value is None else value)
    await db.commit()
    await db.refresh(user)
    return await _user_out_with_permissions(db, user)


def _reject_service_account(user: User) -> None:
    """Keep `/me/pats` to human principals.

    A service account is a `User` row, so a PAT presented by one resolves here
    like any other -- which would let a low-trust CI token enumerate and revoke
    the high-trust tokens an admin issued to the same account, a thing that
    previously needed `service_accounts:manage`. Its tokens stay admin-managed.
    """
    if user.auth_provider == SERVICE_ACCOUNT_PROVIDER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "service_account_tokens_are_managed",
                "detail": (
                    "A service account's tokens are managed by an administrator at "
                    "/admin/service-accounts/{service_account_id}/pats."
                ),
            },
        )


@me_router.post("/me/pats", response_model=PatTokenOut, status_code=status.HTTP_201_CREATED)
async def issue_own_pat(
    body: SelfPatCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_session_only_user),
) -> PatTokenOut:
    """Issue a personal access token for yourself. The secret is shown once.

    This is how a person gets a credential for the CLI without an admin minting
    one for them. The token carries the caller's own identity, so it can do
    exactly what they can and nothing more -- including as their role changes,
    since permissions are resolved from the user at request time rather than
    frozen into the token.

    Reachable **only** with the browser session cookie, never with a bearer
    token: a PAT that could mint PATs would outlive its own revocation, because
    revoking the leaked one leaves every successor it issued working. Unattended
    callers use a service-account token instead, issued by an admin at
    `POST /admin/service-accounts/{service_account_id}/pats`.
    """
    _reject_service_account(user)
    try:
        cred, token = await pats.issue(db, user.id, expires_in_days=body.expires_in_days)
    except pats.TooManyTokens as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "too_many_tokens",
                "detail": (
                    f"You already hold {pats.MAX_LIVE_PATS} tokens, the maximum. "
                    "Revoke one you no longer use and try again."
                ),
            },
        ) from exc
    return PatTokenOut(id=cred.id, token=token, expires_at=cred.expires_at)


@me_router.get("/me/pats", response_model=list[SelfPatOut])
async def list_own_pats(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    authorization: str | None = Header(default=None, include_in_schema=False),
) -> list[SelfPatOut]:
    """Your own tokens: when each was issued, when it expires, and which is in use.

    **Never the secret.** Only a SHA-256 hash of a token is stored, so this cannot
    return one even in principle -- a token is shown once, at creation, and a
    forgotten one is replaced rather than recovered. That matches GitHub and
    GitLab, whose listings are likewise metadata-only.

    Because a hash identifies nothing a person can read, the token making this
    request is marked `current`. Without it a caller holding three tokens sees
    three indistinguishable rows and cannot tell which expiry is the one about to
    break them.
    """
    _reject_service_account(user)
    owned = await pats.list_for(db, user.id)
    presented = (
        hash_token(authorization.removeprefix("Bearer ").strip())
        if authorization and authorization.startswith("Bearer ")
        else None
    )
    return [
        SelfPatOut(
            id=cred.id,
            created_at=cred.created_at,
            expires_at=cred.expires_at,
            current=presented is not None and cred.token_hash == presented,
        )
        for cred in owned
    ]


@me_router.delete("/me/pats/{pat_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_own_pat(
    pat_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> None:
    """Revoke one of your own tokens, including the one making this request.

    Unlike issuing, this accepts a bearer token as well as a session. Revoking
    only ever *removes* access, so a leaked token using it cannot escalate -- and
    a token being able to retire itself is worth more than the nuisance of one
    being used to retire its siblings. GitLab reaches the same conclusion, letting
    any token call its self-revocation route.

    Scoped to the caller's own credentials: another user's token is a 404 rather
    than a 403, so this cannot be used to discover that one exists.
    """
    _reject_service_account(user)
    if not await pats.revoke(db, user.id, pat_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
