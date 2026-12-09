import os
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import false, select

from .db import Audit, Document, Job, Person, SourcePage, Upload

PENDING_JOB_STATUSES = ("QUEUED", "RUNNING", "RETRY_SCHEDULED", "CANCEL_REQUESTED")
CLIENT_ROLES = {"consultancy", "student"}


def visible_people(user):
    query = select(Person).where(Person.deleted_at.is_(None))
    match user.role:
        case "admin":
            return query
        case "consultancy":
            return query.where(Person.consultancy_id == user.id)
        case "student":
            return query.where(Person.student_user_id == user.id)
        case "translator":
            return query.where(Person.translator_id == user.id)
        case "reviewer":
            return query.where(Person.id.in_(select(Document.person_id).where(
                Document.reviewer_id == user.id, Document.deleted_at.is_(None),
                Document.grouping_status == "CONFIRMED",
            )))
    return query.where(false())


def require_role(user, *roles):
    if user.role not in ("admin", *roles):
        raise HTTPException(403, "This action is unavailable to your role")


def managed_student(person):
    return person.student_user_id is not None or person.translator_id is not None


def legacy_automation(user, person):
    return user.role == "admin" and user.is_active and not managed_student(person)


def visible_documents(query, user):
    if user.role == "reviewer":
        return query.where(Document.reviewer_id == user.id, Document.grouping_status == "CONFIRMED")
    if user.role in CLIENT_ROLES:
        return query.where(Document.grouping_status != "SUPERSEDED")
    return query


def person_for(db, user, identifier, lock=False):
    query = visible_people(user).where(Person.id == identifier)
    person = db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)
    if not person:
        raise HTTPException(404, "Student workspace not found")
    return person


def resource_for(db, user, model, identifier):
    item = db.get(model, identifier)
    if item is None or getattr(item, "deleted_at", None):
        raise HTTPException(404, "Resource not found")
    person_for(db, user, item.person_id)
    if user.role == "reviewer" and (model is not Document or item.reviewer_id != user.id
                                    or item.grouping_status != "CONFIRMED"):
        raise HTTPException(404, "Resource not found")
    if user.role in CLIENT_ROLES and model is Document and item.grouping_status == "SUPERSEDED":
        raise HTTPException(404, "Resource not found")
    return item


def source_pages(db, identifier):
    return db.scalars(select(SourcePage).where(SourcePage.document_id == identifier)
                      .order_by(SourcePage.document_page_order)).all()


def snapshot(db, identifier):
    return [[str(page.uploaded_file_id), page.source_page_number]
            for page in source_pages(db, identifier)]


def write_pages(db, document, pages):
    for order, (upload_id, number) in enumerate(pages, 1):
        db.add(SourcePage(document_id=document.id, uploaded_file_id=UUID(str(upload_id)),
                          source_page_number=number, document_page_order=order))


def validate_pages(db, person, pages):
    if len(set(pages)) != len(pages):
        raise HTTPException(422, "Each page may occur only once")
    for upload_id, number in pages:
        upload = db.get(Upload, upload_id)
        if upload is None or upload.person_id != person.id or not 1 <= number <= upload.page_count:
            raise HTTPException(422, "Invalid workspace page")


def queue(db, person_id, user_id, kind, payload, document=None):
    job = Job(person_id=person_id, requested_by=user_id, job_type=kind, payload=payload,
              document_id=document.id if document else None,
              max_attempts=int(os.getenv("JOB_MAX_ATTEMPTS", "3")))
    db.add(job)
    db.flush()
    db.add(Audit(user_id=user_id, action=f"queue_{kind}", resource_id=job.id))
    return job


def translate(db, document, user_id, verify, layout_template_id=None):
    payload = {"pages": snapshot(db, document.id), "revision": document.revision, "verify": verify}
    if document.document_type.strip().lower() not in {"", "unknown"}:
        payload["document_type"] = document.document_type
    if layout_template_id is not None:
        payload["layout_template_id"] = str(layout_template_id)
    return queue(db, document.person_id, user_id, "translation", payload, document)


def pending_translation(db, document_id):
    # The caller holds the workspace row lock until it commits the enqueue decision.
    return db.scalar(select(Job).where(
        Job.document_id == document_id, Job.job_type == "translation",
        Job.status.in_(PENDING_JOB_STATUSES),
    ).limit(1))


def grouping_preferences(db, document, pages, default_verify):
    saved = (document.classification_metadata or {}).get("translation_preferences")
    if saved is not None:
        return saved
    if document.grouping_status != "REVIEW_REQUIRED":
        return {"auto": False, "verify": default_verify}

    # Older groups were written while their identification job was running. Recover
    # the options only when every matching job agrees on them.
    jobs = db.scalars(select(Job).where(
        Job.person_id == document.person_id, Job.job_type == "segmentation",
        Job.status == "SUCCEEDED", Job.started_at <= document.created_at,
        Job.completed_at >= document.created_at,
    ))
    assigned = {tuple(page) for page in pages}
    choices = {(job.payload["auto"], job.payload["verify"]) for job in jobs
               if {"auto", "verify"} <= job.payload.keys()
               and assigned.issubset({tuple(page) for page in job.payload["pages"]})}
    if len(choices) == 1:
        auto, verify = choices.pop()
        return {"auto": auto, "verify": verify}
    return {"auto": False, "verify": default_verify}
