from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import case, func, select

from bot.models import (
    Activity,
    ActivityCashFlow,
    ActivityLoot,
    ActivityResult,
    Attendance,
    AuditLog,
    Enrollment,
    Guild,
    GuildMember,
    ItemMovement,
)
from bot.services.common import ServiceBase, _snapshot


class ReportingOperations(ServiceBase):
    async def set_guild_timezone(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        timezone_name: str,
    ) -> None:
        try:
            ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as error:
            raise ValueError("Zona horaria inválida. Usa un nombre IANA, como America/Bogota.") from error
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            guild = await session.get(Guild, guild_id)
            before = _snapshot(timezone=guild.timezone)
            guild.timezone = timezone_name
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="guild.timezone_changed",
                entity_type="guild",
                entity_id=guild_id,
                before=before,
                after=_snapshot(timezone=timezone_name),
            )

    async def get_guild_timezone(self, guild_id: int) -> str:
        async with self.sessions() as session:
            guild = await session.get(Guild, guild_id)
            return guild.timezone if guild is not None else "UTC"

    async def search_activities(
        self,
        guild_id: int,
        *,
        start_after: datetime | None = None,
        start_before: datetime | None = None,
        category: str | None = None,
        leader_user_id: int | None = None,
        participant_user_id: int | None = None,
        limit: int = 10,
    ) -> list[Activity]:
        statement = select(Activity).where(Activity.guild_id == guild_id)
        if start_after is not None:
            statement = statement.where(Activity.starts_at >= start_after)
        if start_before is not None:
            statement = statement.where(Activity.starts_at < start_before)
        if category is not None:
            statement = statement.where(Activity.category == category)
        if leader_user_id is not None:
            leader_activity_ids = select(Activity.id).join(
                GuildMember, Activity.leader_member_id == GuildMember.id
            ).where(
                Activity.guild_id == guild_id,
                GuildMember.discord_user_id == leader_user_id,
            )
            statement = statement.where(Activity.id.in_(leader_activity_ids))
        if participant_user_id is not None:
            participant_activity_ids = select(Enrollment.activity_id).join(
                GuildMember, Enrollment.guild_member_id == GuildMember.id
            ).where(GuildMember.discord_user_id == participant_user_id)
            statement = statement.where(Activity.id.in_(participant_activity_ids))
        statement = statement.order_by(Activity.starts_at.desc()).limit(limit)
        async with self.sessions() as session:
            result = await session.scalars(statement)
            return list(result)

    async def weekly_report(
        self, guild_id: int, start_at: datetime, end_at: datetime
    ) -> dict[str, int]:
        async with self.sessions() as session:
            activities_count = await session.scalar(
                select(func.count(Activity.id)).where(
                    Activity.guild_id == guild_id,
                    Activity.starts_at >= start_at,
                    Activity.starts_at < end_at,
                )
            )
            completed_count = await session.scalar(
                select(func.count(Activity.id)).where(
                    Activity.guild_id == guild_id,
                    Activity.starts_at >= start_at,
                    Activity.starts_at < end_at,
                    Activity.status.in_(("completed", "archived")),
                )
            )
            attendance_counts = await session.execute(
                select(Attendance.status, func.count(Attendance.id))
                .join(Enrollment, Attendance.enrollment_id == Enrollment.id)
                .join(Activity, Enrollment.activity_id == Activity.id)
                .where(
                    Activity.guild_id == guild_id,
                    Activity.starts_at >= start_at,
                    Activity.starts_at < end_at,
                )
                .group_by(Attendance.status)
            )
            loot_totals = await session.execute(
                select(
                    func.coalesce(
                        func.sum(
                            ActivityLoot.quantity
                            * func.coalesce(ActivityLoot.estimated_unit_silver, 0)
                        ),
                        0,
                    ),
                    func.coalesce(func.sum(ActivityLoot.actual_silver), 0),
                )
                .join(Activity, ActivityLoot.activity_id == Activity.id)
                .where(
                    Activity.guild_id == guild_id,
                    Activity.starts_at >= start_at,
                    Activity.starts_at < end_at,
                )
            )
            statuses = dict(attendance_counts.all())
            estimated_silver, loot_income = loot_totals.one()
            cash_flow_totals = await session.execute(
                select(
                    func.coalesce(
                        func.sum(
                            case(
                                (ActivityCashFlow.kind == "income", ActivityCashFlow.amount),
                                else_=0,
                            )
                        ),
                        0,
                    ),
                    func.coalesce(
                        func.sum(
                            case(
                                (ActivityCashFlow.kind == "expense", ActivityCashFlow.amount),
                                else_=0,
                            )
                        ),
                        0,
                    ),
                )
                .join(Activity, ActivityCashFlow.activity_id == Activity.id)
                .where(
                    Activity.guild_id == guild_id,
                    Activity.starts_at >= start_at,
                    Activity.starts_at < end_at,
                )
            )
            cash_income, expenses = cash_flow_totals.one()
            actual_income = (loot_income or 0) + (cash_income or 0)
            return {
                "activities": activities_count or 0,
                "completed": completed_count or 0,
                "present": statuses.get("present", 0),
                "absent": statuses.get("absent", 0),
                "excused": statuses.get("excused", 0),
                "estimated_silver": estimated_silver or 0,
                "actual_income": actual_income,
                "expenses": expenses or 0,
                "net_silver": actual_income - (expenses or 0),
            }

    async def get_audit_entries(
        self, guild_id: int, activity_id: int, limit: int = 10
    ) -> list[AuditLog]:
        async with self.sessions() as session:
            enrollment_ids = select(Enrollment.id).where(
                Enrollment.activity_id == activity_id
            )
            loot_ids = select(ActivityLoot.id).where(
                ActivityLoot.activity_id == activity_id
            )
            audit_filter = (
                ((AuditLog.entity_type == "activity") & (AuditLog.entity_id == activity_id))
                | (
                    (AuditLog.entity_type == "enrollment")
                    & AuditLog.entity_id.in_(enrollment_ids)
                )
                | (
                    (AuditLog.entity_type == "attendance")
                    & AuditLog.entity_id.in_(
                        select(Attendance.id).where(
                            Attendance.enrollment_id.in_(enrollment_ids)
                        )
                    )
                )
                | (
                    (AuditLog.entity_type == "activity_result")
                    & AuditLog.entity_id.in_(
                        select(ActivityResult.id).where(
                            ActivityResult.activity_id == activity_id
                        )
                    )
                )
                | (
                    (AuditLog.entity_type == "activity_loot")
                    & AuditLog.entity_id.in_(loot_ids)
                )
                | (
                    (AuditLog.entity_type == "activity_cash_flow")
                    & AuditLog.entity_id.in_(
                        select(ActivityCashFlow.id).where(
                            ActivityCashFlow.activity_id == activity_id
                        )
                    )
                )
                | (
                    (AuditLog.entity_type == "item_movement")
                    & AuditLog.entity_id.in_(
                        select(ItemMovement.id).where(
                            ItemMovement.activity_loot_id.in_(loot_ids)
                        )
                    )
                )
            )
            result = await session.scalars(
                select(AuditLog)
                .where(AuditLog.guild_id == guild_id, audit_filter)
                .order_by(AuditLog.occurred_at.desc())
                .limit(limit)
            )
            return list(result)
