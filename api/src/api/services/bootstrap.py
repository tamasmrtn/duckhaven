"""Principals the API seeds for itself on startup."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import settings
from api.models.user import SERVICE_ACCOUNT_PROVIDER, User
from api.services.assistant.identity import ASSISTANT_EMAIL, ASSISTANT_NAME


async def ensure_assistant_service_account(db: AsyncSession) -> None:
    """Create the service account the assistant acts as, if it isn't there yet.

    Turning the assistant on used to mean creating this account by hand and naming
    it in config; the account is fixed now, so startup can make it. It lands with
    the zero-permission ``user`` role and no workspace membership — the same place
    a hand-made service account starts — so enabling the assistant grants no data
    access on its own.

    An existing row is left exactly as it is, **including an inactive one**:
    disabling the account is a deliberate kill switch, and startup must not undo
    it. Deleting it in the admin UI while the assistant is enabled does get it
    back on the next restart, which is the point of seeding it here.

    The absence check is a fast path rather than a guard: concurrent replicas can
    both see no row and both insert, so the loser's unique-key collision is
    swallowed.
    """
    if not settings.assistant_enabled:
        return

    existing = await db.execute(select(User.id).where(User.email == ASSISTANT_EMAIL))
    if existing.scalar_one_or_none() is not None:
        return

    db.add(
        User(
            email=ASSISTANT_EMAIL,
            name=ASSISTANT_NAME,
            password_hash=None,
            role="user",
            auth_provider=SERVICE_ACCOUNT_PROVIDER,
        )
    )
    try:
        await db.commit()
    except IntegrityError:
        # Another replica created it between our check and commit. The account is
        # present, which is the desired end state.
        await db.rollback()
