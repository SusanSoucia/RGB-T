"""add decision evidence

Revision ID: b2c3d4e5f6a7
Revises: a1f2c3d4e5f6
Create Date: 2026-12-22
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "b2c3d4e5f6a7"
down_revision: str | None = "a1f2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "detect_tasks",
        sa.Column("decision_evidence", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("detect_tasks", "decision_evidence")
