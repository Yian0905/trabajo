from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Guild(Base):
    __tablename__ = "guilds"

    discord_guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DiscordUser(Base):
    __tablename__ = "discord_users"

    discord_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class GuildMember(Base):
    __tablename__ = "guild_members"
    __table_args__ = (
        UniqueConstraint("guild_id", "discord_user_id", name="uq_guild_member_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False
    )
    discord_user_id: Mapped[int] = mapped_column(
        ForeignKey("discord_users.discord_user_id", ondelete="CASCADE"), nullable=False
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Character(Base):
    __tablename__ = "characters"
    __table_args__ = (
        UniqueConstraint("guild_id", "normalized_name", name="uq_character_guild_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False
    )
    guild_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(64), nullable=False)
    is_main: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class RoleBinding(Base):
    __tablename__ = "role_bindings"
    __table_args__ = (
        UniqueConstraint("guild_id", "discord_role_id", "permission_code", name="uq_role_permission"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False
    )
    discord_role_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    permission_code: Mapped[str] = mapped_column(String(40), nullable=False)


class GameRole(Base):
    __tablename__ = "game_roles"
    __table_args__ = (
        UniqueConstraint("guild_id", "normalized_name", name="uq_game_role_guild_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(40), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class ActivityComposition(Base):
    __tablename__ = "activity_compositions"
    __table_args__ = (
        UniqueConstraint(
            "guild_id", "normalized_name", name="uq_activity_composition_guild_name"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(80), nullable=False)
    created_by_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ActivityCompositionRole(Base):
    __tablename__ = "activity_composition_roles"
    __table_args__ = (
        UniqueConstraint(
            "composition_id", "game_role_id", name="uq_composition_game_role"
        ),
        CheckConstraint(
            "capacity > 0 AND capacity <= 25", name="ck_composition_role_capacity"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    composition_id: Mapped[int] = mapped_column(
        ForeignKey("activity_compositions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    game_role_id: Mapped[int] = mapped_column(
        ForeignKey("game_roles.id", ondelete="RESTRICT"), nullable=False
    )
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)


class Activity(Base):
    __tablename__ = "activities"
    __table_args__ = (
        CheckConstraint("capacity IS NULL OR capacity > 0", name="ck_activity_capacity_positive"),
        CheckConstraint("confirmed_count >= 0", name="ck_activity_confirmed_count_nonnegative"),
        CheckConstraint(
            "capacity IS NULL OR confirmed_count <= capacity",
            name="ck_activity_capacity_not_exceeded",
        ),
        CheckConstraint(
            "category IN ('pve', 'pvp', 'open_world', 'gathering')",
            name="ck_activity_category",
        ),
        CheckConstraint(
            "status IN ('open', 'closed', 'completed', 'cancelled', 'archived')",
            name="ck_activity_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False, index=True
    )
    creator_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    leader_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    requirements: Mapped[str] = mapped_column(Text, nullable=False, default="")
    location: Mapped[str] = mapped_column(String(120), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    capacity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confirmed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open", index=True)
    discord_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    discord_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class ActivityRoleSlot(Base):
    __tablename__ = "activity_role_slots"
    __table_args__ = (
        UniqueConstraint("activity_id", "game_role_id", name="uq_activity_game_role"),
        CheckConstraint("capacity > 0 AND capacity <= 25", name="ck_role_slot_capacity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    activity_id: Mapped[int] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    game_role_id: Mapped[int] = mapped_column(
        ForeignKey("game_roles.id", ondelete="RESTRICT"), nullable=False
    )
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)


class Enrollment(Base):
    __tablename__ = "enrollments"
    __table_args__ = (
        UniqueConstraint("activity_id", "guild_member_id", name="uq_activity_enrollment_member"),
        CheckConstraint(
            "status IN ('confirmed', 'waitlisted', 'rejected', 'cancelled')",
            name="ck_enrollment_status",
        ),
        CheckConstraint(
            "queue_position IS NULL OR queue_position > 0",
            name="ck_enrollment_queue_position_positive",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    activity_id: Mapped[int] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    guild_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False, index=True
    )
    character_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id"), nullable=True)
    role_slot_id: Mapped[int | None] = mapped_column(
        ForeignKey("activity_role_slots.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    queue_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_by_member_id: Mapped[int | None] = mapped_column(
        ForeignKey("guild_members.id"), nullable=True
    )
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class Attendance(Base):
    __tablename__ = "attendances"
    __table_args__ = (
        UniqueConstraint("enrollment_id", name="uq_attendance_enrollment"),
        CheckConstraint(
            "status IN ('present', 'absent', 'excused')", name="ck_attendance_status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enrollment_id: Mapped[int] = mapped_column(
        ForeignKey("enrollments.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recorded_by_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class ActivityResult(Base):
    __tablename__ = "activity_results"
    __table_args__ = (
        UniqueConstraint("activity_id", name="uq_activity_result"),
        CheckConstraint("outcome IN ('success', 'failure', 'partial', 'unknown')", name="ck_result_outcome"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    activity_id: Mapped[int] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), nullable=False
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ActivityCashFlow(Base):
    __tablename__ = "activity_cash_flows"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('income', 'expense')", name="ck_activity_cash_flow_kind"
        ),
        CheckConstraint("amount > 0", name="ck_activity_cash_flow_amount_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    activity_id: Mapped[int] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(String(200), nullable=False)
    recorded_by_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SilverSettlement(Base):
    __tablename__ = "silver_settlements"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'closed', 'cancelled')", name="ck_silver_settlement_status"
        ),
        CheckConstraint(
            "guild_percent >= 0 AND guild_percent <= 100",
            name="ck_silver_settlement_percent",
        ),
        CheckConstraint("end_at > start_at", name="ck_silver_settlement_period"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    guild_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gross_silver: Mapped[int] = mapped_column(BigInteger, nullable=False)
    guild_silver: Mapped[int] = mapped_column(BigInteger, nullable=False)
    distributed_silver: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_by_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default="open", index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SilverSettlementPayout(Base):
    __tablename__ = "silver_settlement_payouts"
    __table_args__ = (
        UniqueConstraint(
            "settlement_id", "guild_member_id", name="uq_settlement_member_payout"
        ),
        CheckConstraint("amount >= 0", name="ck_settlement_payout_amount"),
        CheckConstraint(
            "status IN ('unpaid', 'paid')", name="ck_settlement_payout_status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    settlement_id: Mapped[int] = mapped_column(
        ForeignKey("silver_settlements.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    guild_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False, index=True
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default="unpaid", index=True
    )
    paid_by_member_id: Mapped[int | None] = mapped_column(
        ForeignKey("guild_members.id"), nullable=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SilverSettlementActivity(Base):
    __tablename__ = "silver_settlement_activities"
    __table_args__ = (
        UniqueConstraint(
            "settlement_id", "activity_id", name="uq_settlement_activity"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    settlement_id: Mapped[int] = mapped_column(
        ForeignKey("silver_settlements.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    activity_id: Mapped[int] = mapped_column(
        ForeignKey("activities.id", ondelete="RESTRICT"), nullable=False
    )


class StorageLocation(Base):
    __tablename__ = "storage_locations"
    __table_args__ = (
        UniqueConstraint("guild_id", "name", name="uq_storage_location_guild_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False
    )
    bank_id: Mapped[int | None] = mapped_column(ForeignKey("banks.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Bank(Base):
    __tablename__ = "banks"
    __table_args__ = (
        UniqueConstraint("guild_id", "name", name="uq_bank_guild_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    manager_member_id: Mapped[int | None] = mapped_column(
        ForeignKey("guild_members.id"), nullable=True
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class ActivityLoot(Base):
    __tablename__ = "activity_loot"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_loot_quantity_positive"),
        CheckConstraint(
            "estimated_unit_silver IS NULL OR estimated_unit_silver >= 0",
            name="ck_loot_estimated_silver_nonnegative",
        ),
        CheckConstraint(
            "actual_silver IS NULL OR actual_silver >= 0",
            name="ck_loot_actual_silver_nonnegative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    activity_id: Mapped[int] = mapped_column(
        ForeignKey("activities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_name: Mapped[str] = mapped_column(String(100), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_unit_silver: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actual_silver: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recorded_by_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ItemMovement(Base):
    __tablename__ = "item_movements"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_item_movement_quantity_positive"),
        CheckConstraint(
            "movement_type IN ('deposit', 'transfer', 'withdrawal', 'adjustment')",
            name="ck_item_movement_type",
        ),
        CheckConstraint(
            "from_location_id IS NOT NULL OR to_location_id IS NOT NULL",
            name="ck_item_movement_has_location",
        ),
        CheckConstraint(
            "from_location_id IS NULL OR to_location_id IS NULL "
            "OR from_location_id != to_location_id",
            name="ck_item_movement_different_locations",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    activity_loot_id: Mapped[int] = mapped_column(
        ForeignKey("activity_loot.id"), nullable=False, index=True
    )
    from_location_id: Mapped[int | None] = mapped_column(
        ForeignKey("storage_locations.id"), nullable=True
    )
    to_location_id: Mapped[int | None] = mapped_column(
        ForeignKey("storage_locations.id"), nullable=True
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    movement_type: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_by_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guilds.discord_guild_id", ondelete="CASCADE"), nullable=False, index=True
    )
    actor_member_id: Mapped[int] = mapped_column(
        ForeignKey("guild_members.id"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    before_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
