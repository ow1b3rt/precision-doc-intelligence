"""Link corrected DOCX versions and confirmed profile facts to their evidence."""

from alembic import op
import sqlalchemy as sa


revision = "cb4c02ec92bb"
down_revision = "0c31b72fa46d"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("translations", sa.Column("correction_base_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_translations_correction_base", "translations", "translations",
                          ["correction_base_id"], ["id"], ondelete="SET NULL")
    op.add_column("profile_facts", sa.Column("confirmed_from_translation_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_profile_facts_confirmed_translation", "profile_facts", "translations",
                          ["confirmed_from_translation_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_constraint("fk_profile_facts_confirmed_translation", "profile_facts", type_="foreignkey")
    op.drop_column("profile_facts", "confirmed_from_translation_id")
    op.drop_constraint("fk_translations_correction_base", "translations", type_="foreignkey")
    op.drop_column("translations", "correction_base_id")
