"""add quiz revision

Revision ID: 2579824376d9
Revises: 02da6bf7287c
Create Date: 2026-12-23 02:28:13.373162

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2579824376d9"
down_revision: str | Sequence[str] | None = "02da6bf7287c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # Existing draft and ready rows start at revision 1.
    op.add_column(
        "quizzes",
        sa.Column(
            "revision", sa.Integer(), nullable=False, server_default=sa.text("1")
        ),
    )
    op.create_check_constraint("ck_quiz_revision", "quizzes", "revision >= 1")
    op.alter_column(
        "quizzes",
        "revision",
        existing_type=sa.Integer(),
        existing_nullable=False,
        server_default=None,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("ck_quiz_revision", "quizzes", type_="check")
    op.drop_column("quizzes", "revision")
