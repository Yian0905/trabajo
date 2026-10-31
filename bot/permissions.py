from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.models import RoleBinding


async def has_permission(
    session: AsyncSession,
    *,
    guild_id: int,
    discord_role_ids: set[int],
    permission_code: str,
) -> bool:
    if not discord_role_ids:
        return False
    result = await session.scalar(
        select(RoleBinding.id).where(
            RoleBinding.guild_id == guild_id,
            RoleBinding.discord_role_id.in_(discord_role_ids),
            RoleBinding.permission_code == permission_code,
        )
    )
    return result is not None
