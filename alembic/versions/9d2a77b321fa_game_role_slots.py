"""game roles and activity sign-up slots

Revision ID: 9d2a77b321fa
Revises: cc017532e4b9
Create Date: 2026-10-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "9d2a77b321fa"
down_revision: Union[str, None] = "cc017532e4b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "game_roles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("normalized_name", sa.String(length=40), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["guild_id"], ["guilds.discord_guild_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "guild_id", "normalized_name", name="uq_game_role_guild_name"
        ),
    )
    op.create_table(
        "activity_role_slots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("activity_id", sa.Integer(), nullable=False),
        sa.Column("game_role_id", sa.Integer(), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "capacity > 0 AND capacity <= 25", name="ck_role_slot_capacity"
        ),
        sa.ForeignKeyConstraint(
            ["activity_id"], ["activities.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["game_role_id"], ["game_roles.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "activity_id", "game_role_id", name="uq_activity_game_role"
        ),
    )
    op.create_index(
        op.f("ix_activity_role_slots_activity_id"),
        "activity_role_slots",
        ["activity_id"],
        unique=False,
    )
    with op.batch_alter_table("enrollments") as batch_op:
        batch_op.add_column(sa.Column("role_slot_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_enrollments_role_slot_id_activity_role_slots",
            "activity_role_slots",
            ["role_slot_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            "ix_enrollments_role_slot_id", ["role_slot_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("enrollments") as batch_op:
        batch_op.drop_index("ix_enrollments_role_slot_id")
        batch_op.drop_constraint(
            "fk_enrollments_role_slot_id_activity_role_slots", type_="foreignkey"
        )
        batch_op.drop_column("role_slot_id")
    op.drop_index(
        op.f("ix_activity_role_slots_activity_id"),
        table_name="activity_role_slots",
    )
    op.drop_table("activity_role_slots")
    op.drop_table("game_roles")
