"""Record provider pass telemetry and the applied verification method."""

from alembic import op
import sqlalchemy as sa


revision = "4d30fd7f9a18"
down_revision = "6c3613bf50c6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("usage", sa.Column("reasoning_tokens", sa.Integer(), nullable=True))
    op.add_column("usage", sa.Column("attempt_number", sa.Integer(), nullable=True))
    op.add_column("translations", sa.Column("verification_method", sa.String(24), nullable=True))


def downgrade():
    op.drop_column("translations", "verification_method")
    op.drop_column("usage", "attempt_number")
    op.drop_column("usage", "reasoning_tokens")
