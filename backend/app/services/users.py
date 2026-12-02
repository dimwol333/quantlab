"""Users: single admin seeded from the environment for the MVP."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import hash_password, verify_password
from app.models import User


async def ensure_admin(session: AsyncSession, settings: Settings) -> User:
    """Create the admin user, or reset its password to the configured one."""
    password = settings.admin_password.get_secret_value()
    user = await session.scalar(select(User).where(User.username == settings.admin_username))
    if user is None:
        user = User(
            username=settings.admin_username,
            password_hash=hash_password(password),
            is_admin=True,
            is_active=True,
        )
        session.add(user)
    elif not verify_password(password, user.password_hash):
        user.password_hash = hash_password(password)
    await session.flush()
    return user


async def authenticate(session: AsyncSession, username: str, password: str) -> User | None:
    user = await session.scalar(select(User).where(User.username == username))
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        return None
    return user


async def get_active_user(session: AsyncSession, username: str) -> User | None:
    user = await session.scalar(select(User).where(User.username == username))
    if user is None or not user.is_active:
        return None
    return user
