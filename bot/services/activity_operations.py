from datetime import datetime, timezone
from typing import TypedDict

from sqlalchemy import String, case, cast, delete, func, or_, select, update

from bot.models import (
    Activity,
    ActivityCashFlow,
    ActivityComposition,
    ActivityCompositionRole,
    ActivityLoot,
    ActivityResult,
    ActivityRoleSlot,
    Enrollment,
    GameRole,
    Attendance,
    ItemMovement,
    SilverSettlementPayout,
    SilverSettlement,
    SilverSettlementActivity,
)
from bot.services.common import ServiceBase, _normalized_name, _snapshot
from bot.services.constants import ACTIVITY_CATEGORIES, _TRANSITIONS


class PurgeActivityPreviewItem(TypedDict):
    id: int
    title: str
    starts_at: datetime
    status: str
    discord_channel_id: int | None
    discord_message_id: int | None


class ProtectedPurgeActivity(TypedDict):
    id: int
    title: str
    settlement_id: int
    settlement_status: str
    unpaid_count: int
    payout_count: int


class ActivityPurgePreview(TypedDict):
    activities: list[PurgeActivityPreviewItem]
    protected_count: int
    protected_activities: list[ProtectedPurgeActivity]
    status_counts: dict[str, int]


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
            if new_state == "archived" and activity.status in ("open", "closed"):
                if not reason.strip():
                    raise ValueError(
                        "Indica el motivo para archivar una actividad que no se realizó."
                    )
                # Keep the internal cancelled state so reports exclude this activity
                # from completed Silver distributions.
                new_state = "cancelled"
            if activity.status == "cancelled" and new_state == "archived":
                raise ValueError("La actividad ya está archivada como no realizada.")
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

    async def preview_activity_purge(
        self,
        guild_id: int,
        start_at: datetime | None,
        end_at: datetime | None,
    ) -> ActivityPurgePreview:
        async with self.sessions() as session:
            candidate_query = select(Activity).where(Activity.guild_id == guild_id)
            if start_at is not None:
                candidate_query = candidate_query.where(Activity.starts_at >= start_at)
            if end_at is not None:
                candidate_query = candidate_query.where(Activity.starts_at < end_at)
            rows = list(
                await session.scalars(
                    candidate_query.order_by(Activity.starts_at, Activity.id)
                )
            )
            activity_ids = [row.id for row in rows]
            protected_ids: set[int] = set()
            for offset in range(0, len(activity_ids), 400):
                chunk_ids = activity_ids[offset : offset + 400]
                protected_ids.update(
                    await session.scalars(
                        select(SilverSettlementActivity.activity_id)
                        .join(
                            SilverSettlement,
                            SilverSettlementActivity.settlement_id == SilverSettlement.id,
                        )
                        .where(
                            SilverSettlement.guild_id == guild_id,
                            SilverSettlementActivity.activity_id.in_(chunk_ids),
                            SilverSettlement.status.in_(("open", "closed")),
                        )
                    )
                )
            eligible = [row for row in rows if row.id not in protected_ids]
            protected_activities: list[ProtectedPurgeActivity] = []
            if protected_ids:
                protected_rows = await session.execute(
                    select(
                        Activity.id,
                        Activity.title,
                        SilverSettlement.id,
                        SilverSettlement.status,
                        func.count(SilverSettlementPayout.id),
                        func.coalesce(
                            func.sum(
                                case(
                                    (SilverSettlementPayout.status == "unpaid", 1),
                                    else_=0,
                                )
                            ),
                            0,
                        ),
                    )
                    .join(
                        SilverSettlementActivity,
                        SilverSettlementActivity.activity_id == Activity.id,
                    )
                    .join(
                        SilverSettlement,
                        SilverSettlement.id
                        == SilverSettlementActivity.settlement_id,
                    )
                    .outerjoin(
                        SilverSettlementPayout,
                        SilverSettlementPayout.settlement_id == SilverSettlement.id,
                    )
                    .where(
                        Activity.guild_id == guild_id,
                        Activity.id.in_(protected_ids),
                        SilverSettlement.status.in_(("open", "closed")),
                    )
                    .group_by(
                        Activity.id,
                        Activity.title,
                        SilverSettlement.id,
                        SilverSettlement.status,
                    )
                    .order_by(Activity.id, SilverSettlement.id)
                )
                for (
                    activity_id,
                    title,
                    settlement_id,
                    settlement_status,
                    payout_count,
                    unpaid_count,
                ) in protected_rows:
                    protected_activities.append(
                        {
                            "id": activity_id,
                            "title": title,
                            "settlement_id": settlement_id,
                            "settlement_status": settlement_status,
                            "unpaid_count": unpaid_count,
                            "payout_count": payout_count,
                        }
                    )
            status_counts: dict[str, int] = {}
            for row in eligible:
                status_counts[row.status] = status_counts.get(row.status, 0) + 1
            return {
                "activities": [
                    {
                        "id": row.id,
                        "title": row.title,
                        "starts_at": row.starts_at,
                        "status": row.status,
                        "discord_channel_id": row.discord_channel_id,
                        "discord_message_id": row.discord_message_id,
                    }
                    for row in eligible
                ],
                "protected_count": len(protected_ids),
                "protected_activities": protected_activities,
                "status_counts": status_counts,
            }

    async def purge_inactive_activities(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_ids: list[int],
    ) -> list[dict[str, int | None]]:
        ids = list(dict.fromkeys(activity_ids))
        if not ids:
            return []
        deleted_posts: list[dict[str, int | None]] = []
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            # Keep each SQL IN clause below SQLite's conservative parameter limit.
            for offset in range(0, len(ids), 400):
                chunk_ids = ids[offset : offset + 400]
                activities = list(
                    await session.scalars(
                        select(Activity)
                        .where(
                            Activity.guild_id == guild_id,
                            Activity.id.in_(chunk_ids),
                        )
                        .with_for_update()
                    )
                )
                if len(activities) != len(chunk_ids):
                    raise ValueError(
                        "El historial cambió desde la vista previa. "
                        "Genera una nueva vista previa."
                    )
                valid_states = {"open", "closed", "completed", "cancelled", "archived"}
                if any(activity.status not in valid_states for activity in activities):
                    raise ValueError(
                        "Hay una actividad con un estado no reconocido; no se eliminó nada."
                    )
                protected_ids = set(
                    await session.scalars(
                        select(SilverSettlementActivity.activity_id)
                        .join(
                            SilverSettlement,
                            SilverSettlementActivity.settlement_id == SilverSettlement.id,
                        )
                        .where(
                            SilverSettlement.guild_id == guild_id,
                            SilverSettlementActivity.activity_id.in_(chunk_ids),
                            SilverSettlement.status.in_(("open", "closed")),
                        )
                    )
                )
                if protected_ids:
                    raise ValueError(
                        "No se eliminó nada: una o más actividades están vinculadas "
                        "a una cuenta de pago abierta o liquidada."
                    )
                cancelled_settlement_ids = list(
                    await session.scalars(
                        select(SilverSettlementActivity.settlement_id)
                        .join(
                            SilverSettlement,
                            SilverSettlementActivity.settlement_id == SilverSettlement.id,
                        )
                        .where(
                            SilverSettlement.guild_id == guild_id,
                            SilverSettlementActivity.activity_id.in_(chunk_ids),
                            SilverSettlement.status == "cancelled",
                        )
                        .distinct()
                    )
                )
                loot_ids = select(ActivityLoot.id).where(
                    ActivityLoot.activity_id.in_(chunk_ids)
                )
                enrollment_ids = select(Enrollment.id).where(
                    Enrollment.activity_id.in_(chunk_ids)
                )
                if cancelled_settlement_ids:
                    await session.execute(
                        delete(SilverSettlementActivity).where(
                            SilverSettlementActivity.activity_id.in_(chunk_ids),
                            SilverSettlementActivity.settlement_id.in_(
                                cancelled_settlement_ids
                            ),
                        )
                    )
                await session.execute(
                    delete(ItemMovement).where(
                        ItemMovement.activity_loot_id.in_(loot_ids)
                    )
                )
                await session.execute(
                    delete(ActivityLoot).where(ActivityLoot.activity_id.in_(chunk_ids))
                )
                await session.execute(
                    delete(Attendance).where(
                        Attendance.enrollment_id.in_(enrollment_ids)
                    )
                )
                await session.execute(
                    delete(Enrollment).where(Enrollment.activity_id.in_(chunk_ids))
                )
                await session.execute(
                    delete(ActivityRoleSlot).where(
                        ActivityRoleSlot.activity_id.in_(chunk_ids)
                    )
                )
                await session.execute(
                    delete(ActivityResult).where(
                        ActivityResult.activity_id.in_(chunk_ids)
                    )
                )
                await session.execute(
                    delete(ActivityCashFlow).where(
                        ActivityCashFlow.activity_id.in_(chunk_ids)
                    )
                )
                for activity in activities:
                    await self._audit(
                        session,
                        guild_id=guild_id,
                        actor_id=actor.id,
                        action="activity.purged",
                        entity_type="activity",
                        entity_id=activity.id,
                        before=_snapshot(
                            title=activity.title,
                            starts_at=activity.starts_at,
                            status=activity.status,
                        ),
                        after=None,
                        reason="Eliminación permanente desde limpieza de historial.",
                    )
                deleted_posts.extend(
                    {
                        "id": activity.id,
                        "discord_channel_id": activity.discord_channel_id,
                        "discord_message_id": activity.discord_message_id,
                    }
                    for activity in activities
                )
                await session.execute(
                    delete(Activity).where(
                        Activity.guild_id == guild_id,
                        Activity.id.in_(chunk_ids),
                    )
                )
        return deleted_posts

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
        self,
        guild_id: int,
        current: str,
        limit: int = 25,
        *,
        include_archived: bool = True,
    ) -> list[Activity]:
        query = select(Activity).where(Activity.guild_id == guild_id)
        if not include_archived:
            query = query.where(
                Activity.status.notin_(("archived", "cancelled"))
            )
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
