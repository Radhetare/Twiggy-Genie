"""Add unique constraint on orders.confirmation_id.

Revision ID: 0002_unique_confirmation_id
Revises: 0001_initial_schema
Create Date: 2026-12-24
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0002_unique_confirmation_id"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "uq_orders_confirmation_id",
        "orders",
        ["confirmation_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_orders_confirmation_id", table_name="orders")
