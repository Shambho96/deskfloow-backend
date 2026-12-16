"""add_shared_room_columns

Revision ID: a8c4e19b2d30
Revises: 5f74ce304618
Create Date: 2026-12-16 22:40:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a8c4e19b2d30"
down_revision: Union[str, Sequence[str], None] = "5f74ce304618"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "rooms",
        sa.Column("is_shared_room", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "rooms",
        sa.Column("bed_capacity", sa.Integer(), server_default=sa.text("1"), nullable=False),
    )
    op.create_check_constraint("chk_room_bed_capacity", "rooms", "bed_capacity >= 1")
    op.add_column(
        "reservations",
        sa.Column("is_shared_booking", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("reservations", "is_shared_booking")
    op.drop_constraint("chk_room_bed_capacity", "rooms", type_="check")
    op.drop_column("rooms", "bed_capacity")
    op.drop_column("rooms", "is_shared_room")
