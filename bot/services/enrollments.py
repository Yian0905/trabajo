from datetime import datetime, timezone

from sqlalchemy import case, func, select, update

from bot.models import (
    Activity,
    Attendance,
    Enrollment,
    GuildMember,
    SilverSettlement,
    SilverSettlementActivity,
)
from bot.services.common import ServiceBase, _snapshot
from bot.services.constants import ATTENDANCE_STATES


class EnrollmentOperations(ServiceBase):
    async def enroll(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
    ) -> tuple[Enrollment, int | None]:
        async with self.sessions() as session, session.begin():
            member = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            activity = await session.scalar(
                select(Activity).where(
                    Activity.id == activity_id, Activity.guild_id == guild_id
                )
            )
            if activity is None:
                raise ValueError("No encontré esa actividad en este servidor.")
            if activity.status != "open":
                raise ValueError("Esta actividad no está aceptando inscripciones.")
            await self._lock_activity(
                session, guild_id, activity_id, open_only=True
            )

            existing = await session.scalar(
                select(Enrollment).where(
                    Enrollment.activity_id == activity_id,
                    Enrollment.guild_member_id == member.id,
                )
            )
            if existing is not None and existing.status in ("confirmed", "waitlisted"):
                raise ValueError("Ya tienes una inscripción activa para esta actividad.")
            if existing is not None:
                prior_attendance = await session.scalar(
                    select(Attendance.id).where(Attendance.enrollment_id == existing.id)
                )
                if prior_attendance is not None:
                    raise ValueError("No puedes volver a inscribirte después de registrar asistencia.")

            reserved = await session.execute(
                update(Activity)
                .where(
                    Activity.id == activity_id,
                    Activity.guild_id == guild_id,
                    Activity.status == "open",
                    (
                        (Activity.capacity.is_(None))
                        | (Activity.confirmed_count < Activity.capacity)
                    ),
                )
                .values(confirmed_count=Activity.confirmed_count + 1)
                .execution_options(synchronize_session=False)
            )
            status = "confirmed" if reserved.rowcount == 1 else "waitlisted"
            if status == "waitlisted":
                current_status = await session.scalar(
                    select(Activity.status).where(Activity.id == activity_id)
                )
                if current_status != "open":
                    raise ValueError("Esta actividad dejó de aceptar inscripciones.")
            queue_position = None
            if status == "waitlisted":
                queue_position = (
                    await session.scalar(
                        select(func.coalesce(func.max(Enrollment.queue_position), 0)).where(
                            Enrollment.activity_id == activity_id,
                            Enrollment.status == "waitlisted",
                        )
                    )
                    or 0
                ) + 1

            if existing is None:
                enrollment = Enrollment(
                    activity_id=activity_id,
                    guild_member_id=member.id,
                    status=status,
                    queue_position=queue_position,
                )
                session.add(enrollment)
            else:
                enrollment = existing
                enrollment.status = status
                enrollment.queue_position = queue_position
                enrollment.requested_at = datetime.now(timezone.utc)
            await session.flush()
            if status == "waitlisted":
                await self._renumber_waitlist(session, activity_id)
                queue_position = enrollment.queue_position
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=member.id,
                action="enrollment.created",
                entity_type="enrollment",
                entity_id=enrollment.id,
                after=_snapshot(status=status, queue_position=queue_position),
            )
            return enrollment, queue_position

    async def cancel_enrollment(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        target_user_id: int | None = None,
    ) -> tuple[str, int | None]:
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            target_id = target_user_id or actor_user_id
            target = await session.scalar(
                select(GuildMember).where(
                    GuildMember.guild_id == guild_id,
                    GuildMember.discord_user_id == target_id,
                )
            )
            if target is None:
                raise ValueError("Ese miembro no tiene inscripción en este servidor.")
            activity = await session.get(Activity, activity_id)
            if activity is None or activity.guild_id != guild_id:
                raise ValueError("No encontré esa actividad en este servidor.")
            await self._lock_activity(session, guild_id, activity_id)
            enrollment = await session.scalar(
                select(Enrollment).where(
                    Enrollment.activity_id == activity_id,
                    Enrollment.guild_member_id == target.id,
                    Enrollment.status.in_(("confirmed", "waitlisted")),
                )
            )
            if enrollment is None:
                raise ValueError("No encontré una inscripción activa para cancelar.")
            old_status = enrollment.status
            enrollment.status = "cancelled"
            enrollment.queue_position = None
            promoted_user_id = None
            if old_status == "confirmed":
                await session.execute(
                    update(Activity)
                    .where(Activity.id == activity_id, Activity.confirmed_count > 0)
                    .values(confirmed_count=Activity.confirmed_count - 1)
                    .execution_options(synchronize_session=False)
                )
                next_enrollment = None
                if enrollment.role_slot_id is not None and activity.status == "open":
                    next_enrollment = await session.scalar(
                        select(Enrollment)
                        .where(
                            Enrollment.activity_id == activity_id,
                            Enrollment.role_slot_id == enrollment.role_slot_id,
                            Enrollment.status == "waitlisted",
                        )
                        .order_by(Enrollment.id)
                        .limit(1)
                    )
                if next_enrollment is not None:
                    reservation = await session.execute(
                        update(Activity)
                        .where(
                            Activity.id == activity_id,
                            Activity.status == "open",
                            (
                                (Activity.capacity.is_(None))
                                | (Activity.confirmed_count < Activity.capacity)
                            ),
                        )
                        .values(confirmed_count=Activity.confirmed_count + 1)
                        .execution_options(synchronize_session=False)
                    )
                    if reservation.rowcount == 1:
                        next_enrollment.status = "confirmed"
                        next_enrollment.queue_position = None
                        promoted_user_id = await session.scalar(
                            select(GuildMember.discord_user_id).where(
                                GuildMember.id == next_enrollment.guild_member_id
                            )
                        )
                        await self._audit(
                            session,
                            guild_id=guild_id,
                            actor_id=actor.id,
                            action="enrollment.promoted",
                            entity_type="enrollment",
                            entity_id=next_enrollment.id,
                            before=_snapshot(status="waitlisted"),
                            after=_snapshot(status="confirmed"),
                        )
            await self._renumber_waitlist(session, activity_id)
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="enrollment.cancelled",
                entity_type="enrollment",
                entity_id=enrollment.id,
                before=_snapshot(status=old_status),
                after=_snapshot(status="cancelled"),
            )
            return old_status, promoted_user_id

    async def moderate_enrollment(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        target_user_id: int,
        new_status: str,
        reason: str,
    ) -> tuple[Enrollment, int | None]:
        if new_status not in ("confirmed", "rejected"):
            raise ValueError("El estado administrativo debe ser confirmed o rejected.")
        if new_status == "rejected" and not reason.strip():
            raise ValueError("Indica el motivo del rechazo.")
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            target = await session.scalar(
                select(GuildMember).where(
                    GuildMember.guild_id == guild_id,
                    GuildMember.discord_user_id == target_user_id,
                )
            )
            activity = await session.scalar(
                select(Activity).where(
                    Activity.id == activity_id, Activity.guild_id == guild_id
                )
            )
            if target is None or activity is None:
                raise ValueError("No encontré la actividad o al miembro en este servidor.")
            if activity.status != "open":
                raise ValueError("Solo se pueden gestionar inscripciones mientras estén abiertas.")
            await self._lock_activity(
                session, guild_id, activity_id, open_only=True
            )
            enrollment = await session.scalar(
                select(Enrollment).where(
                    Enrollment.activity_id == activity_id,
                    Enrollment.guild_member_id == target.id,
                )
            )
            if enrollment is None or enrollment.status not in (
                "confirmed",
                "waitlisted",
            ):
                raise ValueError("El miembro no tiene una inscripción activa.")
            old_status = enrollment.status
            if old_status == new_status:
                raise ValueError(f"La inscripción ya está en estado {new_status}.")

            promoted_user_id = None
            if new_status == "confirmed":
                reservation = await session.execute(
                    update(Activity)
                    .where(
                        Activity.id == activity_id,
                        Activity.status == "open",
                        (
                            (Activity.capacity.is_(None))
                            | (Activity.confirmed_count < Activity.capacity)
                        ),
                    )
                    .values(confirmed_count=Activity.confirmed_count + 1)
                    .execution_options(synchronize_session=False)
                )
                if reservation.rowcount != 1:
                    raise ValueError("No hay cupos disponibles para confirmar a este miembro.")
                enrollment.status = "confirmed"
                enrollment.queue_position = None
            else:
                enrollment.status = "rejected"
                enrollment.queue_position = None
                if old_status == "confirmed":
                    await session.execute(
                        update(Activity)
                        .where(Activity.id == activity_id, Activity.confirmed_count > 0)
                        .values(confirmed_count=Activity.confirmed_count - 1)
                        .execution_options(synchronize_session=False)
                    )
                    next_enrollment = await session.scalar(
                        select(Enrollment)
                        .where(
                            Enrollment.activity_id == activity_id,
                            Enrollment.status == "waitlisted",
                        )
                        .order_by(Enrollment.id)
                        .limit(1)
                    )
                    if next_enrollment is not None:
                        reservation = await session.execute(
                            update(Activity)
                            .where(
                                Activity.id == activity_id,
                                Activity.status == "open",
                                (
                                    (Activity.capacity.is_(None))
                                    | (Activity.confirmed_count < Activity.capacity)
                                ),
                            )
                            .values(confirmed_count=Activity.confirmed_count + 1)
                            .execution_options(synchronize_session=False)
                        )
                        if reservation.rowcount == 1:
                            next_enrollment.status = "confirmed"
                            next_enrollment.queue_position = None
                            promoted_user_id = await session.scalar(
                                select(GuildMember.discord_user_id).where(
                                    GuildMember.id == next_enrollment.guild_member_id
                                )
                            )
                            await self._audit(
                                session,
                                guild_id=guild_id,
                                actor_id=actor.id,
                                action="enrollment.promoted",
                                entity_type="enrollment",
                                entity_id=next_enrollment.id,
                                before=_snapshot(status="waitlisted"),
                                after=_snapshot(status="confirmed"),
                                reason=reason.strip() or None,
                            )
            await self._renumber_waitlist(session, activity_id)
            enrollment.decided_by_member_id = actor.id
            enrollment.decision_note = reason.strip() or None
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action=f"enrollment.{new_status}",
                entity_type="enrollment",
                entity_id=enrollment.id,
                before=_snapshot(status=old_status),
                after=_snapshot(
                    status=new_status,
                ),
                reason=reason.strip() or None,
            )
            return enrollment, promoted_user_id

    async def mark_attendance(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        target_user_id: int,
        status: str,
        arrived_at: datetime | None = None,
        left_at: datetime | None = None,
        notes: str = "",
    ) -> Attendance:
        if status not in ATTENDANCE_STATES:
            raise ValueError(f"Estado inválido. Usa: {', '.join(ATTENDANCE_STATES)}.")
        if arrived_at and left_at and left_at < arrived_at:
            raise ValueError("La hora de salida no puede ser anterior a la llegada.")
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            active_settlement = await session.scalar(
                select(SilverSettlementActivity.id)
                .join(
                    SilverSettlement,
                    SilverSettlementActivity.settlement_id == SilverSettlement.id,
                )
                .where(
                    SilverSettlementActivity.activity_id == activity_id,
                    SilverSettlement.status.in_(("open", "closed")),
                )
                .limit(1)
            )
            if active_settlement is not None:
                raise ValueError(
                    "Esta actividad pertenece a una cuenta de pagos. "
                    "Cancela la cuenta antes de cambiar la asistencia."
                )
            enrollment = await session.scalar(
                select(Enrollment)
                .join(Activity, Enrollment.activity_id == Activity.id)
                .join(GuildMember, Enrollment.guild_member_id == GuildMember.id)
                .where(
                    Activity.guild_id == guild_id,
                    Activity.id == activity_id,
                    GuildMember.discord_user_id == target_user_id,
                    Enrollment.status == "confirmed",
                )
            )
            if enrollment is None:
                raise ValueError("El usuario no tiene una plaza confirmada en esta actividad.")
            attendance = await session.scalar(
                select(Attendance).where(Attendance.enrollment_id == enrollment.id)
            )
            before = (
                _snapshot(
                    status=attendance.status,
                    arrived_at=attendance.arrived_at,
                    left_at=attendance.left_at,
                    notes=attendance.notes,
                )
                if attendance
                else None
            )
            if attendance is None:
                attendance = Attendance(
                    enrollment_id=enrollment.id,
                    status=status,
                    arrived_at=arrived_at,
                    left_at=left_at,
                    recorded_by_member_id=actor.id,
                    notes=notes.strip(),
                )
                session.add(attendance)
            else:
                attendance.status = status
                attendance.arrived_at = arrived_at
                attendance.left_at = left_at
                attendance.recorded_by_member_id = actor.id
                attendance.notes = notes.strip()
            await session.flush(            )
            await self._renumber_waitlist(session, activity_id)
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="attendance.recorded",
                entity_type="attendance",
                entity_id=attendance.id,
                before=before,
                after=_snapshot(
                    status=status,
                    arrived_at=arrived_at,
                    left_at=left_at,
                    notes=notes.strip(),
                ),
            )
            return attendance

    async def mark_attendance_bulk(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        target_user_ids: list[int],
        status: str,
        arrived_at: datetime | None = None,
        left_at: datetime | None = None,
        notes: str = "",
    ) -> int:
        if status not in ATTENDANCE_STATES:
            raise ValueError(f"Estado inválido. Usa: {', '.join(ATTENDANCE_STATES)}.")
        if arrived_at and left_at and left_at < arrived_at:
            raise ValueError("La hora de salida no puede ser anterior a la llegada.")
        user_ids = list(dict.fromkeys(target_user_ids))
        if not user_ids:
            raise ValueError("Selecciona al menos un participante.")
        if status == "present" and arrived_at is None:
            arrived_at = datetime.now(timezone.utc)
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            active_settlement = await session.scalar(
                select(SilverSettlementActivity.id)
                .join(
                    SilverSettlement,
                    SilverSettlementActivity.settlement_id == SilverSettlement.id,
                )
                .where(
                    SilverSettlementActivity.activity_id == activity_id,
                    SilverSettlement.status.in_(("open", "closed")),
                )
                .limit(1)
            )
            if active_settlement is not None:
                raise ValueError(
                    "Esta actividad pertenece a una cuenta de pagos. "
                    "Cancela la cuenta antes de cambiar la asistencia."
                )
            rows = list(
                (
                    await session.execute(
                        select(Enrollment, GuildMember.discord_user_id)
                        .join(Activity, Enrollment.activity_id == Activity.id)
                        .join(
                            GuildMember,
                            Enrollment.guild_member_id == GuildMember.id,
                        )
                        .where(
                            Activity.guild_id == guild_id,
                            Activity.id == activity_id,
                            Enrollment.status == "confirmed",
                            GuildMember.discord_user_id.in_(user_ids),
                        )
                    )
                ).all()
            )
            found_user_ids = {user_id for _, user_id in rows}
            missing_user_ids = set(user_ids) - found_user_ids
            if missing_user_ids:
                raise ValueError(
                    "Solo puedes marcar inscritos con plaza confirmada. "
                    "Revisa la selección; no se guardó ningún cambio."
                )

            for enrollment, user_id in rows:
                attendance = await session.scalar(
                    select(Attendance).where(
                        Attendance.enrollment_id == enrollment.id
                    )
                )
                before = (
                    _snapshot(
                        status=attendance.status,
                        arrived_at=attendance.arrived_at,
                        left_at=attendance.left_at,
                        notes=attendance.notes,
                    )
                    if attendance is not None
                    else None
                )
                if attendance is None:
                    attendance = Attendance(
                        enrollment_id=enrollment.id,
                        status=status,
                        arrived_at=arrived_at,
                        left_at=left_at,
                        recorded_by_member_id=actor.id,
                        notes=notes.strip(),
                    )
                    session.add(attendance)
                    await session.flush()
                else:
                    attendance.status = status
                    attendance.arrived_at = arrived_at
                    attendance.left_at = left_at
                    attendance.recorded_by_member_id = actor.id
                    attendance.notes = notes.strip()
                await session.flush()
                await self._audit(
                    session,
                    guild_id=guild_id,
                    actor_id=actor.id,
                    action="attendance.recorded",
                    entity_type="attendance",
                    entity_id=attendance.id,
                    before=before,
                    after=_snapshot(
                        status=status,
                        arrived_at=attendance.arrived_at,
                        left_at=attendance.left_at,
                        notes=attendance.notes,
                        batch=True,
                        target_user_id=user_id,
                    ),
                )
            return len(rows)

    async def list_enrollments(self, guild_id: int, activity_id: int) -> list[tuple[Enrollment, int]]:
        async with self.sessions() as session:
            result = await session.execute(
                select(Enrollment, GuildMember.discord_user_id)
                .join(GuildMember, Enrollment.guild_member_id == GuildMember.id)
                .join(Activity, Enrollment.activity_id == Activity.id)
                .where(Activity.guild_id == guild_id, Activity.id == activity_id)
                .order_by(
                    case(
                        (Enrollment.status == "confirmed", 0),
                        (Enrollment.status == "waitlisted", 1),
                        else_=2,
                    ),
                    Enrollment.queue_position,
                    Enrollment.id,
                )
            )
            return list(result.all())
