from datetime import datetime
from typing import TypedDict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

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
    SilverSettlement,
    SilverSettlementActivity,
)
from bot.services.common import ServiceBase, _snapshot


class MissingSilverActivity(TypedDict):
    id: int
    title: str


class SilverActivityReport(TypedDict):
    id: int
    title: str
    starts_at: datetime
    creator_user_id: int | None
    gross_silver: int
    guild_silver: int
    distributed_silver: int
    attendee_ids: list[int]
    payouts: dict[int, int]
    has_silver: bool
    has_result: bool


class SilverParticipantTotals(TypedDict):
    activities: int
    silver: int


class SilverDistributionReport(TypedDict):
    activities: list[SilverActivityReport]
    participants: dict[int, SilverParticipantTotals]
    gross_silver: int
    guild_silver: int
    distributed_silver: int
    unassigned_silver: int
    missing_silver: list[MissingSilverActivity]
    missing_results: list[MissingSilverActivity]
    already_settled: int


async def _activity_silver_total(
    session: AsyncSession, activity_id: int
) -> tuple[int, bool]:
    from bot.services.records import _TOTAL_SILVER_DESCRIPTION

    total_record = await session.scalar(
        select(ActivityCashFlow)
        .where(
            ActivityCashFlow.activity_id == activity_id,
            ActivityCashFlow.kind == "income",
            ActivityCashFlow.description == _TOTAL_SILVER_DESCRIPTION,
        )
        .order_by(ActivityCashFlow.id)
        .limit(1)
    )
    if total_record is not None:
        return total_record.amount, True

    legacy_income = await session.scalar(
        select(func.coalesce(func.sum(ActivityCashFlow.amount), 0)).where(
            ActivityCashFlow.activity_id == activity_id,
            ActivityCashFlow.kind == "income",
            ActivityCashFlow.description != _TOTAL_SILVER_DESCRIPTION,
        )
    )
    legacy_loot_silver = await session.scalar(
        select(func.coalesce(func.sum(ActivityLoot.actual_silver), 0)).where(
            ActivityLoot.activity_id == activity_id,
            ActivityLoot.actual_silver.is_not(None),
        )
    )
    legacy_income_count = await session.scalar(
        select(func.count(ActivityCashFlow.id)).where(
            ActivityCashFlow.activity_id == activity_id,
            ActivityCashFlow.kind == "income",
            ActivityCashFlow.description != _TOTAL_SILVER_DESCRIPTION,
        )
    )
    legacy_loot_count = await session.scalar(
        select(func.count(ActivityLoot.id)).where(
            ActivityLoot.activity_id == activity_id,
            ActivityLoot.actual_silver.is_not(None),
        )
    )
    return (
        int(legacy_income or 0) + int(legacy_loot_silver or 0),
        bool(legacy_income_count or legacy_loot_count),
    )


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
        status: str | None = None,
        limit: int = 10,
    ) -> list[Activity]:
        statement = select(Activity).where(Activity.guild_id == guild_id)
        if status is None:
            statement = statement.where(
                Activity.status.in_(("open", "closed", "completed"))
            )
        else:
            statement = statement.where(Activity.status == status)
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

    async def activity_status_summary(
        self, guild_id: int, start_at: datetime, end_at: datetime
    ) -> dict[str, int]:
        async with self.sessions() as session:
            rows = await session.execute(
                select(Activity.status, func.count(Activity.id))
                .where(
                    Activity.guild_id == guild_id,
                    Activity.starts_at >= start_at,
                    Activity.starts_at < end_at,
                )
                .group_by(Activity.status)
            )
            counts = dict(rows.all())
            return {
                "open": counts.get("open", 0),
                "closed": counts.get("closed", 0),
                "completed": counts.get("completed", 0),
                "cancelled": counts.get("cancelled", 0),
                "archived": counts.get("archived", 0),
            }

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

    async def silver_distribution_report(
        self,
        guild_id: int,
        start_at: datetime,
        end_at: datetime,
        guild_percent: int,
    ) -> SilverDistributionReport:
        async with self.sessions() as session:
            settled_activity_ids = (
                select(SilverSettlementActivity.activity_id)
                .join(
                    SilverSettlement,
                    SilverSettlementActivity.settlement_id == SilverSettlement.id,
                )
                .where(
                    SilverSettlement.guild_id == guild_id,
                    SilverSettlement.status.in_(("open", "closed")),
                )
            )
            settled_count = await session.scalar(
                select(func.count(SilverSettlementActivity.id))
                .join(
                    SilverSettlement,
                    SilverSettlementActivity.settlement_id == SilverSettlement.id,
                )
                .join(Activity, SilverSettlementActivity.activity_id == Activity.id)
                .where(
                    SilverSettlement.guild_id == guild_id,
                    SilverSettlement.status.in_(("open", "closed")),
                    Activity.starts_at >= start_at,
                    Activity.starts_at < end_at,
                )
            )
            activities = list(
                await session.scalars(
                    select(Activity)
                    .where(
                        Activity.guild_id == guild_id,
                        Activity.starts_at >= start_at,
                        Activity.starts_at < end_at,
                        Activity.status.in_(("completed", "archived")),
                        Activity.id.not_in(settled_activity_ids),
                    )
                    .order_by(Activity.starts_at, Activity.id)
                )
            )
            participant_totals: dict[int, SilverParticipantTotals] = {}
            activity_reports: list[SilverActivityReport] = []
            activity_ids = [activity.id for activity in activities]
            result_activity_ids = set(
                await session.scalars(
                    select(ActivityResult.activity_id).where(
                        ActivityResult.activity_id.in_(activity_ids)
                    )
                )
            ) if activity_ids else set()
            totals: SilverDistributionReport = {
                "activities": activity_reports,
                "participants": participant_totals,
                "gross_silver": 0,
                "guild_silver": 0,
                "distributed_silver": 0,
                "unassigned_silver": 0,
                "missing_silver": [],
                "missing_results": [],
                "already_settled": settled_count or 0,
            }

            for activity in activities:
                gross_silver, has_silver = await _activity_silver_total(
                    session, activity.id
                )

                attendee_ids = list(
                    await session.scalars(
                        select(GuildMember.discord_user_id)
                        .join(Enrollment, Enrollment.guild_member_id == GuildMember.id)
                        .join(Attendance, Attendance.enrollment_id == Enrollment.id)
                        .where(
                            Enrollment.activity_id == activity.id,
                            Attendance.status == "present",
                        )
                        .distinct()
                        .order_by(GuildMember.discord_user_id)
                    )
                )
                creator_user_id = await session.scalar(
                    select(GuildMember.discord_user_id).where(
                        GuildMember.id == activity.creator_member_id
                    )
                )
                guild_silver = gross_silver * guild_percent // 100
                distributable = gross_silver - guild_silver
                payouts: dict[int, int] = {}
                if attendee_ids:
                    base_share, remainder = divmod(distributable, len(attendee_ids))
                    for index, user_id in enumerate(attendee_ids):
                        share = base_share + (1 if index < remainder else 0)
                        payouts[user_id] = share
                        participant = participant_totals.setdefault(
                            user_id, {"activities": 0, "silver": 0}
                        )
                        participant["activities"] += 1
                        participant["silver"] += share
                else:
                    totals["unassigned_silver"] += distributable

                totals["gross_silver"] += gross_silver
                totals["guild_silver"] += guild_silver
                if attendee_ids:
                    totals["distributed_silver"] += distributable
                if not has_silver:
                    totals["missing_silver"].append(
                        {"id": activity.id, "title": activity.title}
                    )
                has_result = activity.id in result_activity_ids
                if not has_result:
                    totals["missing_results"].append(
                        {"id": activity.id, "title": activity.title}
                    )
                activity_reports.append(
                    {
                        "id": activity.id,
                        "title": activity.title,
                        "starts_at": activity.starts_at,
                        "creator_user_id": creator_user_id,
                        "gross_silver": gross_silver,
                        "guild_silver": guild_silver,
                        "distributed_silver": distributable if attendee_ids else 0,
                        "attendee_ids": attendee_ids,
                        "payouts": payouts,
                        "has_silver": has_silver,
                        "has_result": has_result,
                    }
                )

            return totals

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
