"""track silver payment periods and member payouts

Revision ID: 4ad0e58b19c3
Revises: d1c04a8bb260
Create Date: 2026-10-31 17:10:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "4ad0e58b19c3"
down_revision: Union[str, None] = "d1c04a8bb260"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "silver_settlements",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("guild_percent", sa.Integer(), nullable=False),
        sa.Column("gross_silver", sa.BigInteger(), nullable=False),
        sa.Column("guild_silver", sa.BigInteger(), nullable=False),
        sa.Column("distributed_silver", sa.BigInteger(), nullable=False),
        sa.Column("created_by_member_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=12),
            server_default="open",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('open', 'closed', 'cancelled')", name="ck_silver_settlement_status"
        ),
        sa.CheckConstraint(
            "guild_percent >= 0 AND guild_percent <= 100",
            name="ck_silver_settlement_percent",
        ),
        sa.CheckConstraint("end_at > start_at", name="ck_silver_settlement_period"),
        sa.ForeignKeyConstraint(
            ["created_by_member_id"], ["guild_members.id"]
        ),
        sa.ForeignKeyConstraint(
            ["guild_id"], ["guilds.discord_guild_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_silver_settlements_guild_id"),
        "silver_settlements",
        ["guild_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_silver_settlements_status"),
        "silver_settlements",
        ["status"],
        unique=False,
    )
    op.create_table(
        "silver_settlement_payouts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("settlement_id", sa.Integer(), nullable=False),
        sa.Column("guild_member_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=12),
            server_default="unpaid",
            nullable=False,
        ),
        sa.Column("paid_by_member_id", sa.Integer(), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "amount >= 0", name="ck_settlement_payout_amount"
        ),
        sa.CheckConstraint(
            "status IN ('unpaid', 'paid')", name="ck_settlement_payout_status"
        ),
        sa.ForeignKeyConstraint(
            ["guild_member_id"], ["guild_members.id"]
        ),
        sa.ForeignKeyConstraint(
            ["paid_by_member_id"], ["guild_members.id"]
        ),
        sa.ForeignKeyConstraint(
            ["settlement_id"], ["silver_settlements.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "settlement_id",
            "guild_member_id",
            name="uq_settlement_member_payout",
        ),
    )
    op.create_index(
        op.f("ix_silver_settlement_payouts_settlement_id"),
        "silver_settlement_payouts",
        ["settlement_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_silver_settlement_payouts_guild_member_id"),
        "silver_settlement_payouts",
        ["guild_member_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_silver_settlement_payouts_status"),
        "silver_settlement_payouts",
        ["status"],
        unique=False,
    )
    op.create_table(
        "silver_settlement_activities",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("settlement_id", sa.Integer(), nullable=False),
        sa.Column("activity_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["activity_id"], ["activities.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["settlement_id"], ["silver_settlements.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "settlement_id",
            "activity_id",
            name="uq_settlement_activity",
        ),
    )
    op.create_index(
        op.f("ix_silver_settlement_activities_settlement_id"),
        "silver_settlement_activities",
        ["settlement_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_silver_settlement_activities_settlement_id"),
        table_name="silver_settlement_activities",
    )
    op.drop_table("silver_settlement_activities")
    op.drop_index(
        op.f("ix_silver_settlement_payouts_status"),
        table_name="silver_settlement_payouts",
    )
    op.drop_index(
        op.f("ix_silver_settlement_payouts_guild_member_id"),
        table_name="silver_settlement_payouts",
    )
    op.drop_index(
        op.f("ix_silver_settlement_payouts_settlement_id"),
        table_name="silver_settlement_payouts",
    )
    op.drop_table("silver_settlement_payouts")
    op.drop_index(
        op.f("ix_silver_settlements_status"),
        table_name="silver_settlements",
    )
    op.drop_index(
        op.f("ix_silver_settlements_guild_id"),
        table_name="silver_settlements",
    )
    op.drop_table("silver_settlements")
