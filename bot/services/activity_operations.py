from datetime import datetime, timezone

from sqlalchemy import String, cast, or_, select, update

from bot.models import (
    Activity,
    ActivityComposition,
    ActivityCompositionRole,
    ActivityResult,
    ActivityRoleSlot,
    Enrollment,
    GameRole,
)
from bot.services.common import ServiceBase, _normalized_name, _snapshot
from bot.services.constants import ACTIVITY_CATEGORIES, _TRANSITIONS


class ActivityOperations(ServiceBase):
    async def create_activity(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        category: str,
        title: str,
        starts_at: datetime,
        location: str,
        capacity: int | None,
        description: str = "",
        requirements: str = "",
        composition_name: str | None = None,
    ) -> Activity:
        category = category.casefold()
        if category not in ACTIVITY_CATEGORIES:
            raise ValueError(f"Categoría inválida. Usa: {', '.join(ACTIVITY_CATEGORIES)}.")
        if not title.strip() or not location.strip():
            raise ValueError("El título y la ubicación son obligatorios.")
        if capacity is not None and capacity < 1:
            raise ValueError("El cupo debe ser mayor que cero.")
        if starts_at.tzinfo is None or starts_at.utcoffset() is None:
            starts_at = starts_at.replace(tzinfo=timezone.utc)
        starts_at = starts_at.astimezone(timezone.utc)

        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            activity = Activity(
                guild_id=guild_id,
                creator_member_id=actor.id,
                leader_member_id=actor.id,
                category=category,
                title=title.strip(),
                description=description.strip(),
                requirements=requirements.strip(),
                location=location.strip(),
                starts_at=starts_at,
                capacity=capacity,
                status="open",
            )
            session.add(activity)
            await session.flush()
            composition = None
            if composition_name:
                composition = await session.scalar(
                    select(ActivityComposition).where(
                        ActivityComposition.guild_id == guild_id,
                        ActivityComposition.normalized_name
                        == _normalized_name(composition_name),
                    )
                )
                if composition is None:
                    raise ValueError("No encontré esa composición en este servidor.")
                composition_rows = list(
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
                            .order_by(GameRole.name)
                        )
                    ).all()
                )
                if not composition_rows:
                    raise ValueError("La composición no tiene roles configurados.")
                if any(not role.active for _, role in composition_rows):
                    raise ValueError(
                        "La composición contiene un rol inactivo. Reactívalo antes de usarla."
                    )
                if len(composition_rows) > 25:
                    raise ValueError("La composición supera el límite de 25 roles de Discord.")
                for composition_role, game_role in composition_rows:
                    session.add(
                        ActivityRoleSlot(
                            activity_id=activity.id,
                            game_role_id=game_role.id,
                            capacity=composition_role.capacity,
                        )
                    )
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="activity.created",
                entity_type="activity",
                entity_id=activity.id,
                after=_snapshot(
                    title=activity.title,
                    category=activity.category,
                    starts_at=activity.starts_at,
                    location=activity.location,
                    capacity=activity.capacity,
                    description=activity.description,
                    requirements=activity.requirements,
                    status=activity.status,
                    composition=composition.name if composition else None,
                ),
            )
            return activity

    async def change_activity_state(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        new_state: str,
        reason: str = "",
    ) -> Activity:
        if new_state == "cancelled" and not reason.strip():
            raise ValueError("Indica el motivo de la cancelación.")
        async with self.sessions() as session, session.begin():
            await self._lock_activity(session, guild_id, activity_id)
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            activity = await session.scalar(
                select(Activity).where(
                    Activity.id == activity_id, Activity.guild_id == guild_id
                )
            )
            if activity is None:
                raise ValueError("No encontré esa actividad en este servidor.")
            if new_state not in _TRANSITIONS.get(activity.status, set()):
                raise ValueError(
                    f"No se permite pasar de {activity.status} a {new_state}."
                )
            if new_state == "archived":
                result = await session.scalar(
                    select(ActivityResult.id).where(
                        ActivityResult.activity_id == activity.id
                    )
                )
                if result is None:
                    raise ValueError("Registra el resultado antes de archivar.")
            before = _snapshot(status=activity.status)
            activity.status = new_state
            if new_state == "cancelled":
                enrollments = await session.scalars(
                    select(Enrollment).where(
                        Enrollment.activity_id == activity.id,
                        Enrollment.status.in_(("confirmed", "waitlisted")),
                    )
                )
                for enrollment in enrollments:
                    old_status = enrollment.status
                    enrollment.status = "cancelled"
                    enrollment.queue_position = None
                    await self._audit(
                        session,
                        guild_id=guild_id,
                        actor_id=actor.id,
                        action="enrollment.cancelled",
                        entity_type="enrollment",
                        entity_id=enrollment.id,
                        before=_snapshot(status=old_status),
                        after=_snapshot(status="cancelled"),
                        reason=reason.strip(),
                    )
                activity.confirmed_count = 0
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="activity.state_changed",
                entity_type="activity",
                entity_id=activity.id,
                before=before,
                after=_snapshot(status=new_state),
                reason=reason.strip() or None,
            )
            return activity

    async def get_activity(self, guild_id: int, activity_id: int) -> Activity | None:
        async with self.sessions() as session:
            return await session.scalar(
                select(Activity).where(
                    Activity.id == activity_id, Activity.guild_id == guild_id
                )
            )

    async def set_discord_message(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        channel_id: int,
        message_id: int,
    ) -> None:
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            activity = await session.scalar(
                select(Activity).where(
                    Activity.id == activity_id, Activity.guild_id == guild_id
                )
            )
            if activity is None:
                raise ValueError("No encontré esa actividad en este servidor.")
            before = _snapshot(
                channel_id=activity.discord_channel_id,
                message_id=activity.discord_message_id,
            )
            activity.discord_channel_id = channel_id
            activity.discord_message_id = message_id
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="activity.published",
                entity_type="activity",
                entity_id=activity.id,
                before=before,
                after=_snapshot(channel_id=channel_id, message_id=message_id),
            )

    async def autocomplete_activities(
        self, guild_id: int, current: str, limit: int = 25
    ) -> list[Activity]:
        query = select(Activity).where(Activity.guild_id == guild_id)
        term = str(current).strip().lstrip("#").casefold()
        if term:
            filters = [Activity.title.ilike(f"%{term}%")]
            if term.isdigit():
                filters.append(cast(Activity.id, String).like(f"{term}%"))
            query = query.where(or_(*filters))
        async with self.sessions() as session:
            result = await session.scalars(
                query.order_by(Activity.starts_at.desc(), Activity.id.desc()).limit(limit)
            )
            return list(result)

    async def list_activities(self, guild_id: int, limit: int = 10) -> list[Activity]:
        async with self.sessions() as session:
            result = await session.scalars(
                select(Activity)
                .where(Activity.guild_id == guild_id)
                .order_by(Activity.starts_at.desc())
                .limit(limit)
            )
            return list(result)
