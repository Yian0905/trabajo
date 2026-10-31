"""add reusable activity compositions

Revision ID: d1c04a8bb260
Revises: cc017532e4b9
Create Date: 2026-10-31 15:30:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d1c04a8bb260"
down_revision: Union[str, None] = "cc017532e4b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "activity_compositions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("normalized_name", sa.String(length=80), nullable=False),
        sa.Column("created_by_member_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["created_by_member_id"], ["guild_members.id"]
        ),
        sa.ForeignKeyConstraint(
            ["guild_id"], ["guilds.discord_guild_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "guild_id",
            "normalized_name",
            name="uq_activity_composition_guild_name",
        ),
    )
    op.create_index(
        op.f("ix_activity_compositions_guild_id"),
        "activity_compositions",
        ["guild_id"],
        unique=False,
    )
    op.create_table(
        "activity_composition_roles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("composition_id", sa.Integer(), nullable=False),
        sa.Column("game_role_id", sa.Integer(), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "capacity > 0 AND capacity <= 25",
            name="ck_composition_role_capacity",
        ),
        sa.ForeignKeyConstraint(
            ["composition_id"], ["activity_compositions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["game_role_id"], ["game_roles.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "composition_id",
            "game_role_id",
            name="uq_composition_game_role",
        ),
    )
    op.create_index(
        op.f("ix_activity_composition_roles_composition_id"),
        "activity_composition_roles",
        ["composition_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_activity_composition_roles_composition_id"),
        table_name="activity_composition_roles",
    )
    op.drop_table("activity_composition_roles")
    op.drop_index(
        op.f("ix_activity_compositions_guild_id"),
        table_name="activity_compositions",
    )
    op.drop_table("activity_compositions")
