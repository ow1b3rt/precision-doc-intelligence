import os
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, Uuid, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def now():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Record:
    id = mapped_column(Uuid, primary_key=True, default=uuid4)
    created_at = mapped_column(DateTime(timezone=True), default=now, nullable=False)


class User(Record, Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('admin','consultancy','translator','reviewer','student')",
                                      name="ck_users_role"),)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    email: Mapped[str | None] = mapped_column(String(254))
    display_name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(16))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login_at = mapped_column(DateTime(timezone=True))
    last_assigned_at = mapped_column(DateTime(timezone=True))


class LoginSession(Record, Base):
    __tablename__ = "sessions"
    user_id = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_hash: Mapped[str] = mapped_column(String(64))
    expires_at = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at = mapped_column(DateTime(timezone=True))


class Person(Record, Base):
    __tablename__ = "people"
    created_by = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    consultancy_id = mapped_column(ForeignKey("users.id"), index=True)
    student_user_id = mapped_column(ForeignKey("users.id"), unique=True)
    translator_id = mapped_column(ForeignKey("users.id"), index=True)
    full_name: Mapped[str] = mapped_column(String(160))
    reference_code: Mapped[str] = mapped_column(String(80), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    archived_at = mapped_column(DateTime(timezone=True))
    deleted_at = mapped_column(DateTime(timezone=True))
    updated_at = mapped_column(DateTime(timezone=True), default=now, onupdate=now, nullable=False)

    @property
    def layout_owner_id(self):
        return self.consultancy_id or self.created_by


class Upload(Record, Base):
    __tablename__ = "uploads"
    __table_args__ = (UniqueConstraint("person_id", "sha256"),)
    person_id = mapped_column(ForeignKey("people.id"), index=True, nullable=False)
    uploaded_by = mapped_column(ForeignKey("users.id"), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(240))
    storage_key: Mapped[str] = mapped_column(String(100), unique=True)
    mime_type: Mapped[str] = mapped_column(String(50))
    file_size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    page_count: Mapped[int] = mapped_column(Integer)


class Document(Record, Base):
    __tablename__ = "documents"
    person_id = mapped_column(ForeignKey("people.id"), index=True, nullable=False)
    reviewer_id = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    document_type: Mapped[str] = mapped_column(String(80), default="unknown")
    grouping_status: Mapped[str] = mapped_column(String(24), default="REVIEW_REQUIRED")
    classification_metadata: Mapped[dict | None] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    deleted_at = mapped_column(DateTime(timezone=True))
    archived_at = mapped_column(DateTime(timezone=True))


class SourcePage(Record, Base):
    __tablename__ = "source_pages"
    __table_args__ = (UniqueConstraint("document_id", "document_page_order"),
                      CheckConstraint("source_page_number > 0 AND document_page_order > 0"))
    document_id = mapped_column(ForeignKey("documents.id"), nullable=False, index=True)
    uploaded_file_id = mapped_column(ForeignKey("uploads.id"), nullable=False)
    source_page_number: Mapped[int] = mapped_column(Integer)
    document_page_order: Mapped[int] = mapped_column(Integer)


class Job(Record, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("(job_type IN ('translation', 'preview', 'profile') AND document_id IS NOT NULL) OR "
                        "(job_type IN ('segmentation', 'export') AND document_id IS NULL)", name="ck_jobs_document_kind"),
        CheckConstraint("attempt_count >= 0 AND max_attempts >= 1"),
    )
    person_id = mapped_column(ForeignKey("people.id"), index=True, nullable=False)
    document_id = mapped_column(ForeignKey("documents.id"), index=True)
    requested_by = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    job_type: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(24), index=True, default="QUEUED")
    current_stage: Mapped[str] = mapped_column(String(40), default="queued")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    payload: Mapped[dict] = mapped_column(JSON)
    dispatched_at = mapped_column(DateTime(timezone=True))
    available_at = mapped_column(DateTime(timezone=True), default=now, nullable=False)
    started_at = mapped_column(DateTime(timezone=True))
    heartbeat_at = mapped_column(DateTime(timezone=True))
    completed_at = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    artifact_key: Mapped[str | None] = mapped_column(String(100))


class LayoutTemplate(Record, Base):
    __tablename__ = "layout_templates"
    __table_args__ = (UniqueConstraint("owner_id", "document_type", "version"),
                      UniqueConstraint("owner_id", "document_type", "name", "layout_hash"))
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    document_type: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer)
    layout: Mapped[dict] = mapped_column(JSON)
    layout_hash: Mapped[str] = mapped_column(String(64))
    source_signature: Mapped[dict | None] = mapped_column(JSON)
    approval_status: Mapped[str] = mapped_column(String(20), default="APPROVED", server_default="APPROVED")


class ProfileFact(Record, Base):
    __tablename__ = "profile_facts"
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True, nullable=False)
    section: Mapped[str] = mapped_column(String(24))
    field_key: Mapped[str] = mapped_column(String(100))
    label: Mapped[str] = mapped_column(String(100))
    extracted_value: Mapped[str] = mapped_column(Text)
    value: Mapped[str] = mapped_column(Text)
    source_page_order: Mapped[int] = mapped_column(Integer)
    review_status: Mapped[str] = mapped_column(String(24), default="PROPOSED")
    reviewed_by = mapped_column(ForeignKey("users.id"))
    reviewed_at = mapped_column(DateTime(timezone=True))
    confirmed_from_translation_id = mapped_column(ForeignKey("translations.id", ondelete="SET NULL"))


class Translation(Record, Base):
    __tablename__ = "translations"
    __table_args__ = (UniqueConstraint("document_id", "version"),)
    document_id = mapped_column(ForeignKey("documents.id"), nullable=False, index=True)
    job_id = mapped_column(ForeignKey("jobs.id"), unique=True)
    version: Mapped[int] = mapped_column(Integer)
    source_revision: Mapped[int] = mapped_column(Integer)
    source_pages: Mapped[list] = mapped_column(JSON)
    correction_base_id = mapped_column(ForeignKey("translations.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(120))
    prompt_hash: Mapped[str] = mapped_column(String(64))
    verification_enabled: Mapped[bool] = mapped_column(Boolean)
    verification_method: Mapped[str | None] = mapped_column(String(24))
    profile_status: Mapped[str | None] = mapped_column(String(24))
    profile_conflicts: Mapped[int | None] = mapped_column(Integer)
    layout_template_id = mapped_column(ForeignKey("layout_templates.id"))
    layout_candidate_id = mapped_column(ForeignKey("layout_templates.id"))
    layout_status: Mapped[str | None] = mapped_column(String(24))
    docx_storage_key: Mapped[str] = mapped_column(String(100), unique=True)
    preview_storage_key: Mapped[str | None] = mapped_column(String(100))
    review_status: Mapped[str] = mapped_column(String(24), default="UNREVIEWED")
    review_notes: Mapped[str] = mapped_column(Text, default="")
    reviewed_by = mapped_column(ForeignKey("users.id"))
    reviewed_at = mapped_column(DateTime(timezone=True))


class Notification(Record, Base):
    __tablename__ = "notifications"
    user_id = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    job_id = mapped_column(ForeignKey("jobs.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(100))
    read_at = mapped_column(DateTime(timezone=True))


class Usage(Record, Base):
    __tablename__ = "usage"
    job_id = mapped_column(ForeignKey("jobs.id"), index=True, nullable=False)
    model: Mapped[str] = mapped_column(String(120))
    operation: Mapped[str] = mapped_column(String(30))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cached_input_tokens: Mapped[int] = mapped_column(Integer)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    attempt_number: Mapped[int | None] = mapped_column(Integer)
    processing_duration_ms: Mapped[int | None] = mapped_column(Integer)


class Audit(Record, Base):
    __tablename__ = "audit"
    user_id = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    action: Mapped[str] = mapped_column(String(50))
    resource_id = mapped_column(Uuid)


engine = create_engine(os.getenv("DATABASE_URL", "postgresql+psycopg://documents@localhost/documents"), pool_pre_ping=True)
Session = sessionmaker(engine, expire_on_commit=False)
