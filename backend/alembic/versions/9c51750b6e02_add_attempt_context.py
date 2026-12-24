"""Add immutable gameplay context and start idempotency.

Revision ID: 9c51750b6e02
Revises: 2579824376d9
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9c51750b6e02"
down_revision: str | Sequence[str] | None = "2579824376d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("attempts", sa.Column("request_id", sa.String(36), nullable=True))
    op.add_column(
        "attempts",
        sa.Column("preview", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("attempts", sa.Column("quiz_title", sa.String(255), nullable=True))
    op.add_column("attempts", sa.Column("quiz_revision", sa.Integer(), nullable=True))
    op.add_column("attempts", sa.Column("topic_id", sa.Integer(), nullable=True))
    op.create_index("ix_attempts_topic_id", "attempts", ["topic_id"])
    op.create_foreign_key(
        "fk_attempts_topic_id",
        "attempts",
        "topics",
        ["topic_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_attempt_user_request", "attempts", ["user_id", "request_id"]
    )
    op.create_check_constraint(
        "ck_attempt_context",
        "attempts",
        "request_id IS NULL OR (quiz_title IS NOT NULL AND "
        "quiz_revision IS NOT NULL AND quiz_revision >= 1 AND "
        "topic_id IS NOT NULL AND max_score = 5)",
    )
    op.alter_column(
        "attempts",
        "preview",
        existing_type=sa.Boolean(),
        existing_nullable=False,
        server_default=None,
    )


def downgrade() -> None:
    op.drop_constraint("ck_attempt_context", "attempts", type_="check")
    op.drop_constraint("uq_attempt_user_request", "attempts", type_="unique")
    op.drop_constraint("fk_attempts_topic_id", "attempts", type_="foreignkey")
    op.drop_index("ix_attempts_topic_id", table_name="attempts")
    for name in ("topic_id", "quiz_revision", "quiz_title", "preview", "request_id"):
        op.drop_column("attempts", name)
