from sqlalchemy import select

from bot.models import (
    Activity,
    ActivityCashFlow,
    ActivityLoot,
    ActivityResult,
    ItemMovement,
    StorageLocation,
    SilverSettlement,
    SilverSettlementActivity,
)
from bot.services.common import ServiceBase, _snapshot
from bot.services.constants import RESULT_OUTCOMES


_TOTAL_SILVER_DESCRIPTION = "__activity_silver_total__"


class ActivityRecordOperations(ServiceBase):
    async def record_result(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        summary: str,
        outcome: str,
    ) -> ActivityResult:
        if outcome not in RESULT_OUTCOMES:
            raise ValueError(f"Resultado inválido. Usa: {', '.join(RESULT_OUTCOMES)}.")
        if not summary.strip():
            raise ValueError("El resumen del resultado no puede estar vacío.")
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
            if activity.status != "completed":
                raise ValueError("Finaliza la actividad antes de guardar sus resultados.")
            result = await session.scalar(
                select(ActivityResult).where(ActivityResult.activity_id == activity_id)
            )
            before = (
                _snapshot(summary=result.summary, outcome=result.outcome)
                if result
                else None
            )
            if result is None:
                result = ActivityResult(
                    activity_id=activity_id,
                    summary=summary.strip(),
                    outcome=outcome,
                    recorded_by_member_id=actor.id,
                )
                session.add(result)
            else:
                result.summary = summary.strip()
                result.outcome = outcome
                result.recorded_by_member_id = actor.id
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="activity.result_recorded",
                entity_type="activity_result",
                entity_id=result.id,
                before=before,
                after=_snapshot(summary=result.summary, outcome=outcome),
            )
            return result

    async def add_loot(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        item_name: str,
        quantity: int,
        estimated_unit_silver: int | None,
        actual_silver: int | None,
        location_id: int | None = None,
    ) -> ActivityLoot:
        if not item_name.strip() or quantity < 1:
            raise ValueError("El objeto requiere nombre y cantidad mayor que cero.")
        if estimated_unit_silver is not None and estimated_unit_silver < 0:
            raise ValueError("El valor estimado no puede ser negativo.")
        if actual_silver is not None and actual_silver < 0:
            raise ValueError("El Silver recibido no puede ser negativo.")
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
            if activity.status != "completed":
                raise ValueError("Finaliza la actividad antes de registrar su botín.")
            if location_id is not None:
                location = await session.scalar(
                    select(StorageLocation).where(
                        StorageLocation.id == location_id,
                        StorageLocation.guild_id == guild_id,
                        StorageLocation.active.is_(True),
                    )
                )
                if location is None:
                    raise ValueError("La ubicación no existe o no pertenece a este servidor.")
            loot = ActivityLoot(
                activity_id=activity_id,
                item_name=item_name.strip(),
                quantity=quantity,
                estimated_unit_silver=estimated_unit_silver,
                actual_silver=actual_silver,
                recorded_by_member_id=actor.id,
            )
            session.add(loot)
            await session.flush()
            if location_id is not None:
                movement = ItemMovement(
                    activity_loot_id=loot.id,
                    from_location_id=None,
                    to_location_id=location_id,
                    quantity=quantity,
                    movement_type="deposit",
                    recorded_by_member_id=actor.id,
                )
                session.add(movement)
                await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="loot.recorded",
                entity_type="activity_loot",
                entity_id=loot.id,
                after=_snapshot(
                    item_name=loot.item_name,
                    quantity=quantity,
                    estimated_unit_silver=estimated_unit_silver,
                    actual_silver=actual_silver,
                    location_id=location_id,
                ),
            )
            return loot

    async def record_activity_silver(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        amount: int,
    ) -> ActivityCashFlow:
        if amount < 1:
            raise ValueError("El total de Silver debe ser mayor que cero.")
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
            if activity.status != "completed":
                raise ValueError("Finaliza la actividad antes de registrar el Silver total.")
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
                    "Cancela la cuenta antes de corregir el Silver."
                )

            cash_flow = await session.scalar(
                select(ActivityCashFlow)
                .where(
                    ActivityCashFlow.activity_id == activity_id,
                    ActivityCashFlow.kind == "income",
                    ActivityCashFlow.description == _TOTAL_SILVER_DESCRIPTION,
                )
                .order_by(ActivityCashFlow.id)
                .limit(1)
            )
            before = _snapshot(amount=cash_flow.amount) if cash_flow else None
            if cash_flow is None:
                cash_flow = ActivityCashFlow(
                    activity_id=activity_id,
                    kind="income",
                    amount=amount,
                    description=_TOTAL_SILVER_DESCRIPTION,
                    recorded_by_member_id=actor.id,
                )
                session.add(cash_flow)
            else:
                cash_flow.amount = amount
                cash_flow.recorded_by_member_id = actor.id
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="activity.silver_total_recorded",
                entity_type="activity_cash_flow",
                entity_id=cash_flow.id,
                before=before,
                after=_snapshot(amount=amount),
            )
            return cash_flow

    async def record_cash_flow(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        activity_id: int,
        kind: str,
        amount: int,
        description: str,
    ) -> ActivityCashFlow:
        if kind not in ("income", "expense"):
            raise ValueError("El movimiento debe ser income o expense.")
        if amount <= 0:
            raise ValueError("El importe debe ser mayor que cero.")
        if not description.strip():
            raise ValueError("Describe el ingreso o gasto.")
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
            if activity.status != "completed":
                raise ValueError("Registra ingresos y gastos después de finalizar la actividad.")
            cash_flow = ActivityCashFlow(
                activity_id=activity_id,
                kind=kind,
                amount=amount,
                description=description.strip(),
                recorded_by_member_id=actor.id,
            )
            session.add(cash_flow)
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action=f"activity.{kind}_recorded",
                entity_type="activity_cash_flow",
                entity_id=cash_flow.id,
                after=_snapshot(
                    kind=kind,
                    amount=amount,
                    description=cash_flow.description,
                ),
            )
            return cash_flow
