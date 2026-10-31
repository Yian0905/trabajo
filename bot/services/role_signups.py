from sqlalchemy import func, select

from bot.models import (
    Activity,
    ActivityComposition,
    ActivityCompositionRole,
    ActivityRoleSlot,
    Attendance,
    Enrollment,
    GameRole,
    GuildMember,
)
from bot.services.common import ServiceBase, _normalized_name, _snapshot


class RoleSignupOperations(ServiceBase):
    async def create_game_role(self, *, guild_id: int, name: str) -> GameRole:
        clean = name.strip()
        if not clean or len(clean) > 40:
            raise ValueError("El nombre debe tener entre 1 y 40 caracteres.")
        async with self.sessions() as session, session.begin():
            existing = await session.scalar(
                select(GameRole).where(
                    GameRole.guild_id == guild_id,
                    GameRole.normalized_name == _normalized_name(clean),
                )
            )
            if existing is not None:
                if existing.active:
                    raise ValueError("Ese rol ya existe en este servidor.")
                existing.active = True
                return existing
            role = GameRole(
                guild_id=guild_id,
                name=clean,
                normalized_name=_normalized_name(clean),
                active=True,
            )
            session.add(role)
            await session.flush()
            return role

    async def delete_game_role(self, *, guild_id: int, role_name: str) -> None:
        async with self.sessions() as session, session.begin():
            role = await session.scalar(
                select(GameRole).where(
                    GameRole.normalized_name == _normalized_name(role_name),
                    GameRole.guild_id == guild_id,
                    GameRole.active.is_(True),
                )
            )
            if role is None:
                raise ValueError("No encontré ese rol.")
            in_use = await session.scalar(
                select(ActivityRoleSlot.id)
                .join(Activity, ActivityRoleSlot.activity_id == Activity.id)
                .where(
                    ActivityRoleSlot.game_role_id == role.id,
                    Activity.status.in_(("open", "closed")),
                )
                .limit(1)
            )
            if in_use is not None:
                raise ValueError(
                    "Ese rol tiene cupos en actividades. Quita esos cupos antes de eliminarlo."
                )
            composition_in_use = await session.scalar(
                select(ActivityCompositionRole.id)
                .join(
                    ActivityComposition,
                    ActivityCompositionRole.composition_id == ActivityComposition.id,
                )
                .where(
                    ActivityCompositionRole.game_role_id == role.id,
                )
                .limit(1)
            )
            if composition_in_use is not None:
                raise ValueError(
                    "Ese rol se usa en una composición guardada. Elimina esa composición antes."
                )
            role.active = False

    async def list_game_roles(self, guild_id: int) -> list[GameRole]:
        async with self.sessions() as session:
            result = await session.scalars(
                select(GameRole)
                .where(GameRole.guild_id == guild_id, GameRole.active.is_(True))
                .order_by(GameRole.name)
            )
            return list(result)

    async def add_activity_role(
        self, *, guild_id: int, activity_id: int, role_name: str, capacity: int
    ) -> ActivityRoleSlot:
        if not 1 <= capacity <= 25:
            raise ValueError("La cantidad debe estar entre 1 y 25.")
        async with self.sessions() as session, session.begin():
            activity = await session.scalar(
                select(Activity).where(
                    Activity.id == activity_id, Activity.guild_id == guild_id
                )
            )
            if activity is None:
                raise ValueError("No encontré esa actividad en este servidor.")
            if activity.status != "open":
                raise ValueError("Solo puedes configurar roles en una actividad abierta.")
            role = await session.scalar(
                select(GameRole).where(
                    GameRole.guild_id == guild_id,
                    GameRole.normalized_name == _normalized_name(role_name),
                    GameRole.active.is_(True),
                )
            )
            if role is None:
                raise ValueError("No encontré ese rol de juego. Créalo primero.")
            existing = await session.scalar(
                select(ActivityRoleSlot.id).where(
                    ActivityRoleSlot.activity_id == activity_id,
                    ActivityRoleSlot.game_role_id == role.id,
                )
            )
            if existing is not None:
                raise ValueError("Ese rol ya tiene cupos en esta actividad.")
            count = await session.scalar(
                select(func.count(ActivityRoleSlot.id)).where(
                    ActivityRoleSlot.activity_id == activity_id
                )
            )
            if count >= 25:
                raise ValueError("Discord permite hasta 25 roles seleccionables por actividad.")
            slot = ActivityRoleSlot(
                activity_id=activity_id,
                game_role_id=role.id,
                capacity=capacity,
            )
            session.add(slot)
            await session.flush()
            return slot

    async def remove_activity_role(
        self, *, guild_id: int, activity_id: int, role_name: str
    ) -> None:
        async with self.sessions() as session, session.begin():
            slot = await session.scalar(
                select(ActivityRoleSlot)
                .join(GameRole, ActivityRoleSlot.game_role_id == GameRole.id)
                .join(Activity, ActivityRoleSlot.activity_id == Activity.id)
                .where(
                    Activity.guild_id == guild_id,
                    Activity.id == activity_id,
                    GameRole.normalized_name == _normalized_name(role_name),
                )
            )
            if slot is None:
                raise ValueError("No encontré ese rol en la actividad.")
            active_count = await session.scalar(
                select(func.count(Enrollment.id)).where(
                    Enrollment.role_slot_id == slot.id,
                    Enrollment.status == "confirmed",
                )
            )
            if active_count:
                raise ValueError(
                    "No puedes quitar un rol que ya tiene miembros inscritos. "
                    "Cancela esas inscripciones primero."
                )
            await session.delete(slot)

    async def role_signup_overview(
        self, *, guild_id: int, activity_id: int
    ) -> list[dict[str, object]]:
        async with self.sessions() as session:
            rows = await session.execute(
                select(ActivityRoleSlot, GameRole)
                .join(GameRole, ActivityRoleSlot.game_role_id == GameRole.id)
                .join(Activity, ActivityRoleSlot.activity_id == Activity.id)
                .where(Activity.guild_id == guild_id, Activity.id == activity_id)
                .order_by(GameRole.name)
            )
            overview = []
            for slot, role in rows:
                user_ids = list(
                    await session.scalars(
                        select(GuildMember.discord_user_id)
                        .join(Enrollment, Enrollment.guild_member_id == GuildMember.id)
                        .where(
                            Enrollment.role_slot_id == slot.id,
                            Enrollment.status == "confirmed",
                        )
                        .order_by(Enrollment.requested_at)
                    )
                )
                overview.append(
                    {
                        "slot_id": slot.id,
                        "role_id": role.id,
                        "name": role.name,
                        "capacity": slot.capacity,
                        "user_ids": user_ids,
                    }
                )
            return overview

    async def published_role_activities(self, guild_id: int) -> list[tuple[int, int]]:
        async with self.sessions() as session:
            rows = await session.execute(
                select(Activity.id, Activity.discord_message_id).where(
                    Activity.guild_id == guild_id,
                    Activity.status == "open",
                    Activity.discord_message_id.is_not(None),
                )
            )
            return [(activity_id, message_id) for activity_id, message_id in rows]

    async def enroll_for_game_role(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        role_slot_id: int,
    ) -> tuple[Enrollment, str, int | None]:
        async with self.sessions() as session, session.begin():
            member = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            await self._lock_activity(session, guild_id, activity_id, open_only=True)
            slot = await session.scalar(
                select(ActivityRoleSlot)
                .join(Activity, ActivityRoleSlot.activity_id == Activity.id)
                .where(
                    ActivityRoleSlot.id == role_slot_id,
                    ActivityRoleSlot.activity_id == activity_id,
                    Activity.guild_id == guild_id,
                    Activity.status == "open",
                )
            )
            if slot is None:
                raise ValueError("Ese rol ya no está disponible para esta actividad.")

            existing = await session.scalar(
                select(Enrollment).where(
                    Enrollment.activity_id == activity_id,
                    Enrollment.guild_member_id == member.id,
                )
            )
            if existing is not None and existing.status in ("confirmed", "waitlisted"):
                attended = await session.scalar(
                    select(Attendance.id).where(
                        Attendance.enrollment_id == existing.id
                    )
                )
                if attended is not None:
                    raise ValueError(
                        "No puedes cambiar o cancelar tu rol después de registrar asistencia."
                    )
                if existing.role_slot_id == role_slot_id:
                    previous_status = existing.status
                    previous_slot_id = existing.role_slot_id
                    existing.status = "cancelled"
                    existing.queue_position = None
                    promoted_user_id = None
                    activity = await session.get(Activity, activity_id)
                    if previous_status == "confirmed":
                        if activity.confirmed_count > 0:
                            activity.confirmed_count -= 1
                        next_enrollment = await session.scalar(
                            select(Enrollment)
                            .where(
                                Enrollment.activity_id == activity_id,
                                Enrollment.role_slot_id == role_slot_id,
                                Enrollment.status == "waitlisted",
                            )
                            .order_by(
                                Enrollment.queue_position,
                                Enrollment.id,
                            )
                            .limit(1)
                        )
                        if next_enrollment is not None and (
                            activity.capacity is None
                            or activity.confirmed_count < activity.capacity
                        ):
                            next_enrollment.status = "confirmed"
                            next_enrollment.queue_position = None
                            activity.confirmed_count += 1
                            promoted_user_id = await session.scalar(
                                select(GuildMember.discord_user_id).where(
                                    GuildMember.id == next_enrollment.guild_member_id
                                )
                            )
                            await self._audit(
                                session,
                                guild_id=guild_id,
                                actor_id=member.id,
                                action="enrollment.promoted",
                                entity_type="enrollment",
                                entity_id=next_enrollment.id,
                                before=_snapshot(status="waitlisted"),
                                after=_snapshot(status="confirmed"),
                            )
                    await self._renumber_waitlist(session, activity_id)
                    await session.flush()
                    await self._audit(
                        session,
                        guild_id=guild_id,
                        actor_id=member.id,
                        action="enrollment.cancelled",
                        entity_type="enrollment",
                        entity_id=existing.id,
                        before=_snapshot(
                            status=previous_status,
                            role_slot_id=previous_slot_id,
                        ),
                        after=_snapshot(status="cancelled"),
                    )
                    return existing, "cancelled", promoted_user_id
            elif existing is not None:
                attended = await session.scalar(
                    select(Attendance.id).where(
                        Attendance.enrollment_id == existing.id
                    )
                )
                if attended is not None:
                    raise ValueError(
                        "No puedes volver a inscribirte después de registrar asistencia."
                    )

            occupied = await session.scalar(
                select(func.count(Enrollment.id)).where(
                    Enrollment.role_slot_id == slot.id,
                    Enrollment.status == "confirmed",
                )
            )
            if occupied >= slot.capacity:
                raise ValueError("Ese rol ya está completo.")

            activity = await session.get(Activity, activity_id)
            previous_status = existing.status if existing is not None else None
            previous_slot_id = existing.role_slot_id if existing is not None else None
            if existing is None:
                enrollment = Enrollment(
                    activity_id=activity_id,
                    guild_member_id=member.id,
                    role_slot_id=slot.id,
                    status="confirmed",
                    queue_position=None,
                )
                session.add(enrollment)
                activity.confirmed_count += 1
                action = "enrollment.created"
                result_action = "joined"
            else:
                enrollment = existing
                enrollment.role_slot_id = slot.id
                enrollment.status = "confirmed"
                enrollment.queue_position = None
                if previous_status != "confirmed":
                    activity.confirmed_count += 1
                if previous_status == "waitlisted":
                    await self._renumber_waitlist(session, activity_id)
                action = (
                    "enrollment.role_changed"
                    if previous_status == "confirmed"
                    else "enrollment.reactivated"
                )
                result_action = (
                    "changed" if previous_status == "confirmed" else "joined"
                )

            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=member.id,
                action=action,
                entity_type="enrollment",
                entity_id=enrollment.id,
                before=(
                    _snapshot(status=previous_status, role_slot_id=previous_slot_id)
                    if existing is not None
                    else None
                ),
                after=_snapshot(
                    status="confirmed", role_slot_id=slot.id, role=slot.game_role_id
                ),
            )
            return enrollment, result_action, None
