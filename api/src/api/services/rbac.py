import uuid

from sqlalchemy import bindparam, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.models.rbac import Role, RolePermission
from api.models.user import User
from api.services.delegation import principals_for
from api.services.permissions import SYSTEM_ROLE_PERMISSIONS, Permission

_ROLE_PERMISSIONS = (
    select(RolePermission.permission)
    .join(Role, RolePermission.role_id == Role.id)
    .where(Role.name == bindparam("role"))
)


async def _role_permissions(db: AsyncSession, role: str) -> set[str]:
    result = await db.execute(_ROLE_PERMISSIONS, {"role": role})
    return set(result.scalars().all())


async def user_permissions(db: AsyncSession, user: User) -> set[str]:
    """Return the set of permission strings granted to ``user`` via its role.

    Acting for someone (``services.delegation``), only those both roles grant.
    """
    granted = await _role_permissions(db, user.role)
    for principal in principals_for(db, user.id)[1:]:
        other = await db.get(User, principal)
        granted &= await _role_permissions(db, other.role) if other is not None else set()
    return granted


async def principal_permissions(db: AsyncSession, user_id: uuid.UUID) -> set[str]:
    """``user_permissions`` of the user with id ``user_id``; none for an unknown id."""
    user = await db.get(User, user_id)
    return set() if user is None else await user_permissions(db, user)


async def has_permission(db: AsyncSession, user: User, permission: Permission) -> bool:
    return permission.value in await user_permissions(db, user)


async def seed_roles(db: AsyncSession) -> None:
    """Idempotently ensure the built-in roles and their permissions exist.

    Runs on API startup (and in tests) so the schema always matches the code in
    ``SYSTEM_ROLE_PERMISSIONS`` even if the migration seed was skipped. Existing
    custom roles are left untouched; only the system roles are reconciled.
    """
    for name, permissions in SYSTEM_ROLE_PERMISSIONS.items():
        result = await db.execute(select(Role).where(Role.name == name))
        role = result.scalar_one_or_none()
        if role is None:
            role = Role(name=name, description=f"Built-in {name} role", is_system=True)
            db.add(role)
            await db.flush()

        existing = await db.execute(
            select(RolePermission.permission).where(RolePermission.role_id == role.id)
        )
        have = set(existing.scalars().all())
        want = {p.value for p in permissions}
        for perm in want - have:
            db.add(RolePermission(role_id=role.id, permission=perm))
        for perm in have - want:
            await db.execute(
                RolePermission.__table__.delete().where(
                    RolePermission.role_id == role.id,
                    RolePermission.permission == perm,
                )
            )
    await db.commit()
