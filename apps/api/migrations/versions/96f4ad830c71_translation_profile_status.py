"""Record extraction and evidence comparison outcomes for translations."""

from alembic import op
import sqlalchemy as sa


revision = "96f4ad830c71"
down_revision = "7cf0a8d4e1b2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("translations", sa.Column("profile_status", sa.String(24), nullable=True))
    op.add_column("translations", sa.Column("profile_conflicts", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("translations", "profile_conflicts")
    op.drop_column("translations", "profile_status")
