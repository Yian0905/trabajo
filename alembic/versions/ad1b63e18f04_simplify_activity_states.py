"""simplify activity states

Revision ID: ad1b63e18f04
Revises: 9d2a77b321fa
Create Date: 2026-10-31
"""
from typing import Sequence, Union

from alembic import op


revision: str = "ad1b63e18f04"
down_revision: Union[str, None] = "9d2a77b321fa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Legacy intermediate states now mean registrations are closed.
    op.execute(
        "UPDATE activities SET status = 'open' WHERE status = 'draft'"
    )
    op.execute(
        "UPDATE activities SET status = 'closed' "
        "WHERE status IN ('preparation', 'in_progress')"
    )
    with op.batch_alter_table("activities") as batch_op:
        batch_op.drop_constraint("ck_activity_status", type_="check")
        batch_op.create_check_constraint(
            "ck_activity_status",
            "status IN ('open', 'closed', 'completed', 'cancelled', 'archived')",
        )


def downgrade() -> None:
    with op.batch_alter_table("activities") as batch_op:
        batch_op.drop_constraint("ck_activity_status", type_="check")
        batch_op.create_check_constraint(
            "ck_activity_status",
            "status IN ('draft', 'open', 'closed', 'preparation', "
            "'in_progress', 'completed', 'cancelled', 'archived')",
        )
