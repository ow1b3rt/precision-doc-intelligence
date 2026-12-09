"""Add student accounts and translation and review assignments."""

from alembic import op
import sqlalchemy as sa


revision = "12a4ee873da0"
down_revision = "cb4c02ec92bb"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    old_role = next(check for check in sa.inspect(connection).get_check_constraints("users")
                    if "operator" in check["sqltext"])
    with op.batch_alter_table("users", recreate="always" if not old_role["name"] else "auto") as batch:
        if old_role["name"]:
            batch.drop_constraint(old_role["name"], type_="check")
        batch.add_column(sa.Column("last_assigned_at", sa.DateTime(timezone=True)))
    op.execute(sa.text("UPDATE sessions SET revoked_at = CURRENT_TIMESTAMP WHERE revoked_at IS NULL "
                       "AND user_id IN (SELECT id FROM users WHERE role = 'operator')"))
    op.execute(sa.text("UPDATE users SET role = 'consultancy', is_active = false WHERE role = 'operator'"))
    with op.batch_alter_table("users") as batch:
        batch.create_check_constraint("ck_users_role", "role IN ('admin','consultancy','translator','reviewer','student')")
    with op.batch_alter_table("people") as batch:
        for column in ("consultancy_id", "student_user_id", "translator_id"):
            batch.add_column(sa.Column(column, sa.Uuid()))
            batch.create_foreign_key(f"fk_people_{column}", "users", [column], ["id"])
            if column != "student_user_id":
                batch.create_index(f"ix_people_{column}", [column])
        batch.create_unique_constraint("uq_people_student_user_id", ["student_user_id"])
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("reviewer_id", sa.Uuid()))
        batch.create_foreign_key("fk_documents_reviewer_id", "users", ["reviewer_id"], ["id"])
        batch.create_index("ix_documents_reviewer_id", ["reviewer_id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM users WHERE role <> 'admin' LIMIT 1")).first():
        raise RuntimeError("Restore a pre-upgrade backup to preserve account and assignment data.")
    with op.batch_alter_table("documents") as batch:
        batch.drop_index("ix_documents_reviewer_id")
        batch.drop_constraint("fk_documents_reviewer_id", type_="foreignkey")
        batch.drop_column("reviewer_id")
    with op.batch_alter_table("people") as batch:
        batch.drop_constraint("uq_people_student_user_id", type_="unique")
        for column in ("consultancy_id", "student_user_id", "translator_id"):
            if column != "student_user_id":
                batch.drop_index(f"ix_people_{column}")
            batch.drop_constraint(f"fk_people_{column}", type_="foreignkey")
            batch.drop_column(column)
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("ck_users_role", type_="check")
        batch.drop_column("last_assigned_at")
        batch.create_check_constraint("ck_users_role", "role IN ('admin','operator')")
