from datetime import datetime, timezone
from typing import TypedDict

from sqlalchemy import func, select

from bot.models import (
    Activity,
    Attendance,
    Enrollment,
    GuildMember,
    SilverSettlement,
    SilverSettlementActivity,
    SilverSettlementPayout,
)
from bot.services.common import ServiceBase, _snapshot
from bot.services.reporting import _activity_silver_total


class SettlementActivityDetails(TypedDict):
    id: int
    title: str
    starts_at: datetime
    creator_user_id: int | None
    gross_silver: int
    guild_silver: int
    distributed_silver: int
    attendee_count: int
    attendee_ids: list[int]
    has_silver: bool


class SettlementPayoutDetails(TypedDict):
    id: int
    discord_user_id: int
    amount: int
    status: str
    paid_at: datetime | None


class SettlementDetails(TypedDict):
    settlement: SilverSettlement
    payouts: list[SettlementPayoutDetails]
    activity_ids: list[int]
    activities: list[SettlementActivityDetails]
    paid_count: int
    total_count: int


class SettlementOperations(ServiceBase):
    async def create_silver_settlement(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        start_at: datetime,
        end_at: datetime,
        guild_percent: int,
    ) -> SilverSettlement:
        if not 0 <= guild_percent <= 100:
            raise ValueError("El porcentaje del gremio debe estar entre 0 y 100.")
        if start_at >= end_at:
            raise ValueError("El inicio del periodo debe ser anterior al final.")

        report = await self.silver_distribution_report(
            guild_id, start_at, end_at, guild_percent
        )
        activity_reports = report["activities"]
        if not activity_reports:
            raise ValueError("No hay actividades finalizadas pendientes de pago en ese periodo.")
        if report["missing_silver"]:
            titles = ", ".join(item["title"] for item in report["missing_silver"])
            raise ValueError(
                f"Registra el Silver antes de crear el pago. Falta en: {titles}."
            )
        if report["missing_results"]:
            titles = ", ".join(item["title"] for item in report["missing_results"])
            raise ValueError(
                f"Registra el resultado antes de crear el pago. Falta en: {titles}."
            )
        if report["unassigned_silver"]:
            titles = ", ".join(
                item["title"]
                for item in activity_reports
                if item["gross_silver"] and not item["attendee_ids"]
            )
            raise ValueError(
                "Marca la asistencia antes de pagar; hay Silver sin asistentes "
                f"para repartir{': ' + titles if titles else ''}."
            )
        participants = report["participants"]
        if not participants:
            raise ValueError("No hay participantes con asistencia para crear pagos.")

        activity_ids = [item["id"] for item in activity_reports]
        discord_user_ids = list(participants)
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            used_activity_id = await session.scalar(
                select(SilverSettlementActivity.activity_id)
                .join(
                    SilverSettlement,
                    SilverSettlementActivity.settlement_id == SilverSettlement.id,
                )
                .where(
                    SilverSettlementActivity.activity_id.in_(activity_ids),
                    SilverSettlement.status.in_(("open", "closed")),
                )
                .limit(1)
            )
            if used_activity_id is not None:
                raise ValueError(
                    "Una o más actividades ya pertenecen a otra cuenta de pagos."
                )
            members = list(
                await session.scalars(
                    select(GuildMember).where(
                        GuildMember.guild_id == guild_id,
                        GuildMember.discord_user_id.in_(discord_user_ids),
                    )
                )
            )
            member_by_user_id = {
                member.discord_user_id: member for member in members
            }
            if len(member_by_user_id) != len(discord_user_ids):
                raise ValueError(
                    "No pude asociar todos los asistentes con miembros de este servidor."
                )

            settlement = SilverSettlement(
                guild_id=guild_id,
                start_at=start_at,
                end_at=end_at,
                guild_percent=guild_percent,
                gross_silver=report["gross_silver"],
                guild_silver=report["guild_silver"],
                distributed_silver=report["distributed_silver"],
                created_by_member_id=actor.id,
                status="open",
            )
            session.add(settlement)
            await session.flush()
            for activity_id in activity_ids:
                session.add(
                    SilverSettlementActivity(
                        settlement_id=settlement.id,
                        activity_id=activity_id,
                    )
                )
            for discord_user_id, details in participants.items():
                session.add(
                    SilverSettlementPayout(
                        settlement_id=settlement.id,
                        guild_member_id=member_by_user_id[discord_user_id].id,
                        amount=details["silver"],
                        status="unpaid",
                    )
                )
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="silver_settlement.created",
                entity_type="silver_settlement",
                entity_id=settlement.id,
                after=_snapshot(
                    start_at=start_at,
                    end_at=end_at,
                    guild_percent=guild_percent,
                    gross_silver=settlement.gross_silver,
                    guild_silver=settlement.guild_silver,
                    distributed_silver=settlement.distributed_silver,
                    activity_ids=activity_ids,
                    payout_count=len(discord_user_ids),
                ),
            )
            return settlement

    async def cancel_silver_settlement(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        settlement_id: int,
    ) -> None:
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            settlement = await session.scalar(
                select(SilverSettlement)
                .where(
                    SilverSettlement.guild_id == guild_id,
                    SilverSettlement.id == settlement_id,
                )
                .with_for_update()
            )
            if settlement is None or settlement.status != "open":
                raise ValueError("No encontré una cuenta de pagos abierta con ese ID.")
            paid_count = await session.scalar(
                select(func.count(SilverSettlementPayout.id)).where(
                    SilverSettlementPayout.settlement_id == settlement_id,
                    SilverSettlementPayout.status == "paid",
                )
            )
            if paid_count:
                raise ValueError(
                    "No se puede cancelar una cuenta con pagos marcados. "
                    "Marca primero esos pagos como No pagado."
                )
            settlement.status = "cancelled"
            settlement.closed_at = datetime.now(timezone.utc)
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="silver_settlement.cancelled",
                entity_type="silver_settlement",
                entity_id=settlement.id,
                before=_snapshot(status="open"),
                after=_snapshot(status="cancelled"),
            )

    async def list_open_settlements(
        self, guild_id: int, limit: int = 25
    ) -> list[SilverSettlement]:
        async with self.sessions() as session:
            result = await session.scalars(
                select(SilverSettlement)
                .where(
                    SilverSettlement.guild_id == guild_id,
                    SilverSettlement.status == "open",
                )
                .order_by(SilverSettlement.created_at.desc())
                .limit(limit)
            )
            return list(result)

    async def list_recent_settlements(
        self, guild_id: int, limit: int = 10
    ) -> list[SilverSettlement]:
        async with self.sessions() as session:
            result = await session.scalars(
                select(SilverSettlement)
                .where(SilverSettlement.guild_id == guild_id)
                .order_by(SilverSettlement.created_at.desc())
                .limit(limit)
            )
            return list(result)

    async def get_settlement_details(
        self, guild_id: int, settlement_id: int
    ) -> SettlementDetails | None:
        async with self.sessions() as session:
            settlement = await session.scalar(
                select(SilverSettlement).where(
                    SilverSettlement.guild_id == guild_id,
                    SilverSettlement.id == settlement_id,
                )
            )
            if settlement is None:
                return None
            payout_rows = await session.execute(
                select(
                    SilverSettlementPayout.id,
                    GuildMember.discord_user_id,
                    SilverSettlementPayout.amount,
                    SilverSettlementPayout.status,
                    SilverSettlementPayout.paid_at,
                )
                .join(
                    GuildMember,
                    SilverSettlementPayout.guild_member_id == GuildMember.id,
                )
                .where(
                    SilverSettlementPayout.settlement_id == settlement.id
                )
                .order_by(GuildMember.discord_user_id)
            )
            activities = list(
                await session.scalars(
                    select(Activity)
                    .join(
                        SilverSettlementActivity,
                        SilverSettlementActivity.activity_id == Activity.id,
                    )
                    .where(SilverSettlementActivity.settlement_id == settlement.id)
                    .order_by(Activity.starts_at, Activity.id)
                )
            )
            activity_details: list[SettlementActivityDetails] = []
            for activity in activities:
                gross_silver, has_silver = await _activity_silver_total(
                    session, activity.id
                )
                attendee_count = await session.scalar(
                    select(func.count(func.distinct(GuildMember.discord_user_id)))
                    .join(Enrollment, Enrollment.guild_member_id == GuildMember.id)
                    .join(Attendance, Attendance.enrollment_id == Enrollment.id)
                    .where(
                        Enrollment.activity_id == activity.id,
                        Attendance.status == "present",
                    )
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
                guild_silver = gross_silver * settlement.guild_percent // 100
                activity_details.append(
                    {
                        "id": activity.id,
                        "title": activity.title,
                        "starts_at": activity.starts_at,
                        "creator_user_id": creator_user_id,
                        "gross_silver": gross_silver,
                        "guild_silver": guild_silver,
                        "distributed_silver": (
                            gross_silver - guild_silver if attendee_count else 0
                        ),
                        "attendee_count": attendee_count or 0,
                        "attendee_ids": attendee_ids,
                        "has_silver": has_silver,
                    }
                )
            paid_count = await session.scalar(
                select(func.count(SilverSettlementPayout.id)).where(
                    SilverSettlementPayout.settlement_id == settlement.id,
                    SilverSettlementPayout.status == "paid",
                )
            )
            total_count = await session.scalar(
                select(func.count(SilverSettlementPayout.id)).where(
                    SilverSettlementPayout.settlement_id == settlement.id
                )
            )
            return {
                "settlement": settlement,
                "payouts": [
                    {
                        "id": row.id,
                        "discord_user_id": row.discord_user_id,
                        "amount": row.amount,
                        "status": row.status,
                        "paid_at": row.paid_at,
                    }
                    for row in payout_rows
                ],
                "activity_ids": [activity.id for activity in activities],
                "activities": activity_details,
                "paid_count": paid_count or 0,
                "total_count": total_count or 0,
            }

    async def set_settlement_payout_status(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        settlement_id: int,
        target_user_id: int,
        status: str,
    ) -> dict[str, object]:
        if status not in ("paid", "unpaid"):
            raise ValueError("El estado debe ser Pagado o No pagado.")
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            settlement = await session.scalar(
                select(SilverSettlement)
                .where(
                    SilverSettlement.guild_id == guild_id,
                    SilverSettlement.id == settlement_id,
                )
                .with_for_update()
            )
            if settlement is None:
                raise ValueError("No encontré esa cuenta de pagos.")
            if settlement.status != "open":
                raise ValueError("Esta cuenta ya está cerrada; sus pagos no se pueden cambiar.")
            payout = await session.scalar(
                select(SilverSettlementPayout)
                .join(
                    GuildMember,
                    SilverSettlementPayout.guild_member_id == GuildMember.id,
                )
                .where(
                    SilverSettlementPayout.settlement_id == settlement.id,
                    GuildMember.guild_id == guild_id,
                    GuildMember.discord_user_id == target_user_id,
                )
                .with_for_update()
            )
            if payout is None:
                raise ValueError("Ese miembro no tiene un pago en esta cuenta.")
            old_status = payout.status
            if old_status == status:
                raise ValueError("Ese pago ya tiene ese estado.")
            payout.status = status
            payout.paid_by_member_id = actor.id if status == "paid" else None
            payout.paid_at = datetime.now(timezone.utc) if status == "paid" else None
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action=f"silver_payout.{status}",
                entity_type="silver_settlement_payout",
                entity_id=payout.id,
                before=_snapshot(status=old_status),
                after=_snapshot(
                    status=status,
                    amount=payout.amount,
                    target_user_id=target_user_id,
                ),
            )

            unpaid_count = await session.scalar(
                select(func.count(SilverSettlementPayout.id)).where(
                    SilverSettlementPayout.settlement_id == settlement.id,
                    SilverSettlementPayout.status == "unpaid",
                )
            )
            archived_ids: list[int] = []
            closed = False
            if unpaid_count == 0:
                settlement.status = "closed"
                settlement.closed_at = datetime.now(timezone.utc)
                activity_ids = list(
                    await session.scalars(
                        select(SilverSettlementActivity.activity_id).where(
                            SilverSettlementActivity.settlement_id == settlement.id
                        )
                    )
                )
                for activity_id in activity_ids:
                    activity = await session.get(Activity, activity_id)
                    if activity is None:
                        raise ValueError(
                            "No encontré una actividad incluida en la cuenta de pagos."
                        )
                    if activity.status == "completed":
                        previous_status = activity.status
                        activity.status = "archived"
                        archived_ids.append(activity.id)
                        await self._audit(
                            session,
                            guild_id=guild_id,
                            actor_id=actor.id,
                            action="activity.archived_after_payment",
                            entity_type="activity",
                            entity_id=activity.id,
                            before=_snapshot(status=previous_status),
                            after=_snapshot(status="archived"),
                            reason=f"Cuenta de pagos #{settlement.id} completada.",
                        )
                    elif activity.status != "archived":
                        raise ValueError(
                            f"La actividad #{activity.id} cambió de estado y no se pudo archivar."
                        )
                closed = True
                await self._audit(
                    session,
                    guild_id=guild_id,
                    actor_id=actor.id,
                    action="silver_settlement.closed",
                    entity_type="silver_settlement",
                    entity_id=settlement.id,
                    before=_snapshot(status="open"),
                    after=_snapshot(status="closed"),
                )
            paid_count = await session.scalar(
                select(func.count(SilverSettlementPayout.id)).where(
                    SilverSettlementPayout.settlement_id == settlement.id,
                    SilverSettlementPayout.status == "paid",
                )
            )
            return {
                "settlement_id": settlement.id,
                "status": status,
                "amount": payout.amount,
                "paid_count": paid_count or 0,
                "total_count": (paid_count or 0) + (unpaid_count or 0),
                "closed": closed,
                "archived_activity_ids": archived_ids,
            }
    async def set_settlement_payouts_paid_bulk(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        settlement_id: int,
        target_user_ids: list[int],
    ) -> dict[str, object]:
        user_ids = list(dict.fromkeys(target_user_ids))
        if not user_ids:
            raise ValueError("Selecciona al menos un miembro.")
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            settlement = await session.scalar(
                select(SilverSettlement)
                .where(
                    SilverSettlement.guild_id == guild_id,
                    SilverSettlement.id == settlement_id,
                )
                .with_for_update()
            )
            if settlement is None or settlement.status != "open":
                raise ValueError("La cuenta ya no está abierta o no existe.")
            rows = list(
                (
                    await session.execute(
                        select(SilverSettlementPayout, GuildMember.discord_user_id)
                        .join(
                            GuildMember,
                            SilverSettlementPayout.guild_member_id == GuildMember.id,
                        )
                        .where(
                            SilverSettlementPayout.settlement_id == settlement.id,
                            GuildMember.guild_id == guild_id,
                            GuildMember.discord_user_id.in_(user_ids),
                        )
                        .with_for_update()
                    )
                ).all()
            )
            payout_by_user = {user_id: payout for payout, user_id in rows}
            if set(payout_by_user) != set(user_ids):
                raise ValueError(
                    "La selección cambió. Revisa quiénes siguen teniendo un pago."
                )
            if any(payout.status != "unpaid" for payout in payout_by_user.values()):
                raise ValueError(
                    "Al menos un miembro ya no tiene un pago pendiente. "
                    "No se guardó ningún cambio."
                )
            now = datetime.now(timezone.utc)
            for user_id in user_ids:
                payout = payout_by_user[user_id]
                old_status = payout.status
                payout.status = "paid"
                payout.paid_by_member_id = actor.id
                payout.paid_at = now
                await session.flush()
                await self._audit(
                    session,
                    guild_id=guild_id,
                    actor_id=actor.id,
                    action="silver_payout.paid",
                    entity_type="silver_settlement_payout",
                    entity_id=payout.id,
                    before=_snapshot(status=old_status),
                    after=_snapshot(
                        status="paid",
                        amount=payout.amount,
                        target_user_id=user_id,
                        batch=True,
                    ),
                )
            unpaid_count = await session.scalar(
                select(func.count(SilverSettlementPayout.id)).where(
                    SilverSettlementPayout.settlement_id == settlement.id,
                    SilverSettlementPayout.status == "unpaid",
                )
            )
            total_count = await session.scalar(
                select(func.count(SilverSettlementPayout.id)).where(
                    SilverSettlementPayout.settlement_id == settlement.id
                )
            )
            archived_ids: list[int] = []
            closed = False
            if unpaid_count == 0:
                settlement.status = "closed"
                settlement.closed_at = now
                activity_ids = list(
                    await session.scalars(
                        select(SilverSettlementActivity.activity_id).where(
                            SilverSettlementActivity.settlement_id == settlement.id
                        )
                    )
                )
                for activity_id in activity_ids:
                    activity = await session.get(Activity, activity_id)
                    if activity is None:
                        raise ValueError(
                            "No encontré una actividad incluida en la cuenta de pagos."
                        )
                    if activity.status == "completed":
                        previous_status = activity.status
                        activity.status = "archived"
                        archived_ids.append(activity.id)
                        await self._audit(
                            session,
                            guild_id=guild_id,
                            actor_id=actor.id,
                            action="activity.archived_after_payment",
                            entity_type="activity",
                            entity_id=activity.id,
                            before=_snapshot(status=previous_status),
                            after=_snapshot(status="archived"),
                            reason=f"Cuenta de pagos #{settlement.id} completada.",
                        )
                    elif activity.status != "archived":
                        raise ValueError(
                            f"La actividad #{activity.id} cambió de estado "
                            "y no se pudo archivar."
                        )
                closed = True
                await self._audit(
                    session,
                    guild_id=guild_id,
                    actor_id=actor.id,
                    action="silver_settlement.closed",
                    entity_type="silver_settlement",
                    entity_id=settlement.id,
                    before=_snapshot(status="open"),
                    after=_snapshot(status="closed"),
                )
            paid_count = await session.scalar(
                select(func.count(SilverSettlementPayout.id)).where(
                    SilverSettlementPayout.settlement_id == settlement.id,
                    SilverSettlementPayout.status == "paid",
                )
            )
            return {
                "settlement_id": settlement.id,
                "batch_paid_count": len(user_ids),
                "paid_count": paid_count or 0,
                "total_count": total_count or 0,
                "closed": closed,
                "archived_activity_ids": archived_ids,
            }
