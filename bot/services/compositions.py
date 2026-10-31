from sqlalchemy import delete, select

from bot.models import (
    ActivityComposition,
    ActivityCompositionRole,
    GameRole,
)
from bot.services.common import ServiceBase, _normalized_name, _snapshot


class CompositionOperations(ServiceBase):
    async def create_composition(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        name: str,
        role_allocations: list[tuple[str, int]],
    ) -> ActivityComposition:
        clean_name = name.strip()
        if not clean_name or len(clean_name) > 80:
            raise ValueError("El nombre debe tener entre 1 y 80 caracteres.")
        if not 1 <= len(role_allocations) <= 25:
            raise ValueError("La composición debe incluir entre 1 y 25 roles.")

        requested: dict[str, tuple[str, int]] = {}
        for role_name, capacity in role_allocations:
            clean_role = role_name.strip()
            normalized = _normalized_name(clean_role)
            if not clean_role:
                raise ValueError("Cada rol debe tener un nombre.")
            if normalized in requested:
                raise ValueError(f"El rol **{clean_role}** está repetido.")
            if not 1 <= capacity <= 25:
                raise ValueError(
                    f"La cantidad de **{clean_role}** debe estar entre 1 y 25."
                )
            requested[normalized] = (clean_role, capacity)

        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            duplicate = await session.scalar(
                select(ActivityComposition.id).where(
                    ActivityComposition.guild_id == guild_id,
                    ActivityComposition.normalized_name
                    == _normalized_name(clean_name),
                )
            )
            if duplicate is not None:
                raise ValueError("Ya existe una composición con ese nombre.")

            roles = list(
                await session.scalars(
                    select(GameRole).where(
                        GameRole.guild_id == guild_id,
                        GameRole.active.is_(True),
                    )
                )
            )
            available = {role.normalized_name: role for role in roles}
            missing = [
                display_name
                for normalized, (display_name, _) in requested.items()
                if normalized not in available
            ]
            if missing:
                available_names = ", ".join(sorted(role.name for role in roles))
                raise ValueError(
                    f"No encontré estos roles: {', '.join(missing)}. "
                    f"Roles existentes: {available_names or 'ninguno'}."
                )

            composition = ActivityComposition(
                guild_id=guild_id,
                name=clean_name,
                normalized_name=_normalized_name(clean_name),
                created_by_member_id=actor.id,
            )
            session.add(composition)
            await session.flush()
            for normalized, (_, capacity) in requested.items():
                session.add(
                    ActivityCompositionRole(
                        composition_id=composition.id,
                        game_role_id=available[normalized].id,
                        capacity=capacity,
                    )
                )
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="activity.composition_created",
                entity_type="activity_composition",
                entity_id=composition.id,
                after=_snapshot(
                    name=composition.name,
                    roles=[
                        {
                            "name": available[normalized].name,
                            "capacity": capacity,
                        }
                        for normalized, (_, capacity) in requested.items()
                    ],
                ),
            )
            return composition

    async def delete_composition(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        name: str,
    ) -> None:
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            composition = await session.scalar(
                select(ActivityComposition).where(
                    ActivityComposition.guild_id == guild_id,
                    ActivityComposition.normalized_name == _normalized_name(name),
                )
            )
            if composition is None:
                raise ValueError("No encontré esa composición.")
            role_rows = list(
                (
                    await session.execute(
                        select(ActivityCompositionRole, GameRole)
                        .join(
                            GameRole,
                            ActivityCompositionRole.game_role_id == GameRole.id,
                        )
                        .where(
                            ActivityCompositionRole.composition_id == composition.id
                        )
                    )
                ).all()
            )
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="activity.composition_deleted",
                entity_type="activity_composition",
                entity_id=composition.id,
                before=_snapshot(
                    name=composition.name,
                    roles=[
                        {"name": role.name, "capacity": composition_role.capacity}
                        for composition_role, role in role_rows
                    ],
                ),
            )
            await session.execute(
                delete(ActivityCompositionRole).where(
                    ActivityCompositionRole.composition_id == composition.id
                )
            )
            await session.delete(composition)

    async def list_compositions(self, guild_id: int) -> list[dict[str, object]]:
        async with self.sessions() as session:
            compositions = list(
                await session.scalars(
                    select(ActivityComposition)
                    .where(ActivityComposition.guild_id == guild_id)
                    .order_by(ActivityComposition.name)
                )
            )
            results = []
            for composition in compositions:
                role_rows = await session.execute(
                    select(GameRole.name, ActivityCompositionRole.capacity)
                    .join(
                        ActivityCompositionRole,
                        ActivityCompositionRole.game_role_id == GameRole.id,
                    )
                    .where(
                        ActivityCompositionRole.composition_id == composition.id
                    )
                    .order_by(GameRole.name)
                )
                results.append(
                    {
                        "id": composition.id,
                        "name": composition.name,
                        "roles": [
                            {"name": role_name, "capacity": capacity}
                            for role_name, capacity in role_rows
                        ],
                    }
                )
            return results
