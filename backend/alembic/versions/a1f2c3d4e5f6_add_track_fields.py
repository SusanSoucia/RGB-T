"""add tracker fields to detections

Revision ID: a1f2c3d4e5f6
Revises: 623adac90229
Create Date: 2026-12-21
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "a1f2c3d4e5f6"
down_revision: str | None = "623adac90229"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("detections", sa.Column("track_id", sa.Integer(), nullable=True))
    op.add_column(
        "detections",
        sa.Column("track_state", sa.String(length=16), nullable=False, server_default=""),
    )
    op.add_column(
        "detections",
        sa.Column("alert_allowed", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )


def downgrade() -> None:
    op.drop_column("detections", "alert_allowed")
    op.drop_column("detections", "track_state")
    op.drop_column("detections", "track_id")
