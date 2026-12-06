"""Add person profile evidence and reusable translation layout versions."""

from alembic import op
import sqlalchemy as sa


revision = "7cf0a8d4e1b2"
down_revision = "4d30fd7f9a18"
branch_labels = None
depends_on = None


def upgrade():
    checks = sa.inspect(op.get_bind()).get_check_constraints("jobs")
    old = next(check["name"] for check in checks if "job_type" in check["sqltext"] and "document_id" in check["sqltext"])
    op.drop_constraint(old, "jobs", type_="check")
    op.create_check_constraint("ck_jobs_document_kind", "jobs",
        "(job_type IN ('translation', 'preview', 'profile') AND document_id IS NOT NULL) OR "
        "(job_type IN ('segmentation', 'export') AND document_id IS NULL)")
    op.create_table("layout_templates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("document_type", sa.String(80), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("layout", sa.JSON(), nullable=False),
        sa.Column("layout_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("owner_id", "document_type", "version"),
        sa.UniqueConstraint("owner_id", "document_type", "name", "layout_hash"))
    op.create_index("ix_layout_templates_owner_id", "layout_templates", ["owner_id"])
    op.create_table("profile_facts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("section", sa.String(24), nullable=False),
        sa.Column("field_key", sa.String(100), nullable=False),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("extracted_value", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("source_page_order", sa.Integer(), nullable=False),
        sa.Column("review_status", sa.String(24), nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)))
    op.create_index("ix_profile_facts_job_id", "profile_facts", ["job_id"])
    op.add_column("translations", sa.Column("layout_template_id", sa.Uuid()))
    op.add_column("translations", sa.Column("layout_status", sa.String(24)))
    op.create_foreign_key("fk_translations_layout_template", "translations", "layout_templates", ["layout_template_id"], ["id"])


def downgrade():
    # The prior job-kind constraint cannot represent stored profile jobs.
    if op.get_bind().execute(sa.text("SELECT 1 FROM jobs WHERE job_type = 'profile' LIMIT 1")).first():
        raise RuntimeError("Profile jobs exist. Restore an earlier database backup to roll back this migration.")
    op.drop_constraint("fk_translations_layout_template", "translations", type_="foreignkey")
    op.drop_column("translations", "layout_status")
    op.drop_column("translations", "layout_template_id")
    op.drop_table("profile_facts")
    op.drop_table("layout_templates")
    op.drop_constraint("ck_jobs_document_kind", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_document_kind", "jobs",
        "(job_type IN ('translation', 'preview') AND document_id IS NOT NULL) OR "
        "(job_type IN ('segmentation', 'export') AND document_id IS NULL)")
