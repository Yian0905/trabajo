import json
import unicodedata
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.models import Activity, AuditLog, Base, DiscordUser, Enrollment, Guild, GuildMember


def _normalized_name(name: str) -> str:
    return unicodedata.normalize("NFKC", name).strip().casefold()


def _snapshot(**values: Any) -> str:
    return json.dumps(values, ensure_ascii=True, sort_keys=True, default=str)


class ServiceBase:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self.sessions = sessions

    async def _insert_if_missing(
        self,
        session: AsyncSession,
        model: type[Base],
        values: dict[str, Any],
        unique_columns: list[str],
    ) -> None:
        dialect_name = session.get_bind().dialect.name
        if dialect_name == "sqlite":
            statement = sqlite_insert(model).values(**values).on_conflict_do_nothing(
                index_elements=unique_columns
            )
        elif dialect_name == "postgresql":
            statement = postgresql_insert(model).values(**values).on_conflict_do_nothing(
                index_elements=unique_columns
            )
        else:
            raise RuntimeError(f"El motor de base de datos no está soportado: {dialect_name}.")
        await session.execute(statement)

    async def _lock_activity(
        self,
        session: AsyncSession,
        guild_id: int,
        activity_id: int,
        *,
        open_only: bool = False,
    ) -> None:
        statement = update(Activity).where(
            Activity.id == activity_id, Activity.guild_id == guild_id
        )
        if open_only:
            statement = statement.where(Activity.status == "open")
        result = await session.execute(
            statement.values(confirmed_count=Activity.confirmed_count)
        )
        if result.rowcount != 1:
            raise ValueError("No encontré una actividad disponible en este servidor.")

    async def _renumber_waitlist(
        self, session: AsyncSession, activity_id: int
    ) -> None:
        waitlisted = await session.scalars(
            select(Enrollment)
            .where(
                Enrollment.activity_id == activity_id,
                Enrollment.status == "waitlisted",
            )
            .order_by(Enrollment.id)
        )
        for position, enrollment in enumerate(waitlisted, start=1):
            enrollment.queue_position = position

    async def _ensure_member(
        self,
        session: AsyncSession,
        guild_id: int,
        guild_name: str,
        user_id: int,
    ) -> GuildMember:
        await self._insert_if_missing(
            session,
            DiscordUser,
            {"discord_user_id": user_id},
            ["discord_user_id"],
        )
        await self._insert_if_missing(
            session,
            Guild,
            {"discord_guild_id": guild_id, "name": guild_name},
            ["discord_guild_id"],
        )
        member = await session.scalar(
            select(GuildMember).where(
                GuildMember.guild_id == guild_id,
                GuildMember.discord_user_id == user_id,
            )
        )
        if member is None:
            await self._insert_if_missing(
                session,
                GuildMember,
                {"guild_id": guild_id, "discord_user_id": user_id},
                ["guild_id", "discord_user_id"],
            )
            member = await session.scalar(
                select(GuildMember).where(
                    GuildMember.guild_id == guild_id,
                    GuildMember.discord_user_id == user_id,
                )
            )
            if member is None:
                raise RuntimeError("No se pudo registrar el miembro del gremio.")
        return member

    async def _audit(
        self,
        session: AsyncSession,
        *,
        guild_id: int,
        actor_id: int,
        action: str,
        entity_type: str,
        entity_id: int,
        before: str | None = None,
        after: str | None = None,
        reason: str | None = None,
    ) -> None:
        session.add(
            AuditLog(
                guild_id=guild_id,
                actor_member_id=actor_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                before_json=before,
                after_json=after,
                reason=reason,
            )
        )
