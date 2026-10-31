from sqlalchemy import case, func, select, update

from bot.models import Activity, ActivityLoot, Bank, ItemMovement, StorageLocation
from bot.services.common import ServiceBase, _snapshot


class StorageOperations(ServiceBase):
    async def create_bank(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        name: str,
        manager_user_id: int | None = None,
    ) -> Bank:
        if not name.strip():
            raise ValueError("El nombre del banco es obligatorio.")
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            manager_id = None
            if manager_user_id is not None:
                manager = await self._ensure_member(
                    session, guild_id, guild_name, manager_user_id
                )
                manager_id = manager.id
            bank = Bank(
                guild_id=guild_id,
                name=name.strip(),
                manager_member_id=manager_id,
            )
            session.add(bank)
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="storage.bank_created",
                entity_type="bank",
                entity_id=bank.id,
                after=_snapshot(name=bank.name, manager_member_id=manager_id),
            )
            return bank

    async def create_storage_location(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        name: str,
        description: str = "",
        bank_id: int | None = None,
    ) -> StorageLocation:
        if not name.strip():
            raise ValueError("El nombre de la ubicación es obligatorio.")
        async with self.sessions() as session, session.begin():
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            if bank_id is not None:
                bank = await session.scalar(
                    select(Bank).where(
                        Bank.id == bank_id,
                        Bank.guild_id == guild_id,
                        Bank.active.is_(True),
                    )
                )
                if bank is None:
                    raise ValueError("El banco no existe o no pertenece a este servidor.")
            location = StorageLocation(
                guild_id=guild_id,
                bank_id=bank_id,
                name=name.strip(),
                description=description.strip(),
            )
            session.add(location)
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="storage.location_created",
                entity_type="storage_location",
                entity_id=location.id,
                after=_snapshot(name=location.name, bank_id=bank_id),
            )
            return location

    async def move_loot(
        self,
        *,
        guild_id: int,
        guild_name: str,
        actor_user_id: int,
        loot_id: int,
        quantity: int,
        from_location_id: int | None,
        to_location_id: int | None,
    ) -> ItemMovement:
        if quantity < 1:
            raise ValueError("La cantidad debe ser mayor que cero.")
        if from_location_id is None and to_location_id is None:
            raise ValueError("Indica una ubicación de origen o destino.")
        if from_location_id == to_location_id:
            raise ValueError("El origen y el destino deben ser distintos.")
        async with self.sessions() as session, session.begin():
            await session.execute(
                update(ActivityLoot)
                .where(ActivityLoot.id == loot_id)
                .values(quantity=ActivityLoot.quantity)
                .execution_options(synchronize_session=False)
            )
            actor = await self._ensure_member(
                session, guild_id, guild_name, actor_user_id
            )
            loot_and_status = await session.execute(
                select(ActivityLoot, Activity.status)
                .join(Activity, ActivityLoot.activity_id == Activity.id)
                .where(ActivityLoot.id == loot_id, Activity.guild_id == guild_id)
            )
            row = loot_and_status.first()
            if row is None:
                raise ValueError("No encontré ese registro de botín en este servidor.")
            loot, activity_status = row
            if activity_status != "completed":
                raise ValueError("Solo se puede mover botín de una actividad finalizada.")
            for location_id in (from_location_id, to_location_id):
                if location_id is not None:
                    location_exists = await session.scalar(
                        select(StorageLocation.id).where(
                            StorageLocation.id == location_id,
                            StorageLocation.guild_id == guild_id,
                            StorageLocation.active.is_(True),
                        )
                    )
                    if location_exists is None:
                        raise ValueError("La ubicación no existe o no pertenece a este servidor.")
            if from_location_id is not None:
                balance = await session.scalar(
                    select(
                        func.coalesce(
                            func.sum(
                                case(
                                    (ItemMovement.to_location_id == from_location_id, ItemMovement.quantity),
                                    else_=0,
                                )
                                - case(
                                    (ItemMovement.from_location_id == from_location_id, ItemMovement.quantity),
                                    else_=0,
                                )
                            ),
                            0,
                        )
                    ).where(ItemMovement.activity_loot_id == loot_id)
                )
                if balance < quantity:
                    raise ValueError(
                        f"Solo hay {balance} unidades disponibles en la ubicación de origen."
                    )
            else:
                stored_quantity = await session.scalar(
                    select(
                        func.coalesce(
                            func.sum(
                                case(
                                    (ItemMovement.to_location_id.is_not(None), ItemMovement.quantity),
                                    else_=0,
                                )
                                - case(
                                    (ItemMovement.from_location_id.is_not(None), ItemMovement.quantity),
                                    else_=0,
                                )
                            ),
                            0,
                        )
                    ).where(ItemMovement.activity_loot_id == loot_id)
                )
                if stored_quantity + quantity > loot.quantity:
                    raise ValueError(
                        f"Solo quedan {loot.quantity - stored_quantity} unidades sin almacenar."
                    )
            movement_type = (
                "deposit"
                if from_location_id is None
                else "withdrawal"
                if to_location_id is None
                else "transfer"
            )
            movement = ItemMovement(
                activity_loot_id=loot_id,
                from_location_id=from_location_id,
                to_location_id=to_location_id,
                quantity=quantity,
                movement_type=movement_type,
                recorded_by_member_id=actor.id,
            )
            session.add(movement)
            await session.flush()
            await self._audit(
                session,
                guild_id=guild_id,
                actor_id=actor.id,
                action="loot.moved",
                entity_type="item_movement",
                entity_id=movement.id,
                after=_snapshot(
                    loot_id=loot_id,
                    quantity=quantity,
                    from_location_id=from_location_id,
                    to_location_id=to_location_id,
                ),
            )
            return movement
