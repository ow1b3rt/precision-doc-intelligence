"""Track source format evidence and automatically saved layout candidates."""

from alembic import op
import sqlalchemy as sa


revision = "0c31b72fa46d"
down_revision = "96f4ad830c71"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("layout_templates", sa.Column("source_signature", sa.JSON(), nullable=True))
    op.add_column("layout_templates", sa.Column("approval_status", sa.String(20), server_default="APPROVED", nullable=False))
    op.add_column("translations", sa.Column("layout_candidate_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_translations_layout_candidate", "translations", "layout_templates", ["layout_candidate_id"], ["id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM layout_templates WHERE approval_status = 'CANDIDATE' LIMIT 1")).first():
        raise RuntimeError("Layout candidates exist. Restore an earlier database backup to roll back this migration.")
    op.drop_constraint("fk_translations_layout_candidate", "translations", type_="foreignkey")
    op.drop_column("translations", "layout_candidate_id")
    op.drop_column("layout_templates", "approval_status")
    op.drop_column("layout_templates", "source_signature")
