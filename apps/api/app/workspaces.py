import os
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select

from .db import Audit, Document, Job, Person, SourcePage, Upload


def visible_people(user):
    query = select(Person).where(Person.deleted_at.is_(None))
    if user.role != "admin":
        query = query.where(Person.created_by == user.id)
    return query


def person_for(db, user, identifier, lock=False):
    query = visible_people(user).where(Person.id == identifier)
    person = db.scalar(query.with_for_update() if lock else query)
    if not person:
        raise HTTPException(404, "Workspace not found")
    return person


def resource_for(db, user, model, identifier):
    item = db.get(model, identifier)
    if item is None or getattr(item, "deleted_at", None):
        raise HTTPException(404, "Resource not found")
    person_for(db, user, item.person_id)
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


def translate(db, document, user_id, verify):
    return queue(db, document.person_id, user_id, "translation",
                 {"pages": snapshot(db, document.id), "revision": document.revision, "verify": verify},
                 document)
