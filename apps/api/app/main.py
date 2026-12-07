import asyncio
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import aliased
from starlette.background import BackgroundTask

from date_rules import apply_ad_dates, with_ad_dates
from .corrections import correction_matches
from .db import (Audit, Document, Job, LayoutTemplate, Notification, Person, ProfileFact, Session, SourcePage,
                 Translation, Upload, Usage, User, now)
from .editor_docx import editor_docx
from .highlights import apply_highlights, highlight_list
from .layouts import learn_approved_translation, template_from
from .profiles import extraction_states, profile_query, profile_sections
from .security import COOKIE, CSRF_COOKIE, SECURE, authenticate, authenticated, database, find_session, issue_session, redis, same_origin
from .storage import MAX_BYTES, allocate, path_for, render_page, same_word_contents, save_stream, source_pdf, validate_word
from .workspaces import (PENDING_JOB_STATUSES, grouping_preferences, pending_translation, person_for,
                         queue, resource_for, snapshot, translate, validate_pages, visible_people, write_pages)

app = FastAPI(title="Nepali Document Intelligence", docs_url=None, redoc_url=None, openapi_url=None)
api = APIRouter(prefix="/api/v1")
db_dep = Depends(database)
auth_dep = Depends(authenticated)
live_previews = BoundedSemaphore(2)


@app.middleware("http")
async def protect_responses(request, call_next):
    identifier = str(uuid4())
    try:
        length = request.headers.get("content-length")
        if request.method == "POST" and request.headers.get("content-type", "").startswith("multipart/form-data"):
            if length is None or not length.isdecimal():
                return JSONResponse({"detail": "Content-Length required"}, status_code=411)
            limit = MAX_BYTES * (10 if request.url.path.endswith("/uploads") else 1) + 65536
            if int(length) > limit:
                return JSONResponse({"detail": "Upload exceeds the size limit"}, status_code=413)
        response = await call_next(request)
    except Exception as exc:
        logging.getLogger(__name__).error("request=%s error_type=%s", identifier, type(exc).__name__)
        response = JSONResponse({"detail": "Request could not be completed"}, status_code=500)
    response.headers.update({"Cache-Control": "no-store, no-transform", "X-Content-Type-Options": "nosniff",
                             "X-Frame-Options": "SAMEORIGIN", "X-Request-ID": identifier})
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    return JSONResponse({"detail": [{"loc": error["loc"], "type": error["type"]}
                                   for error in exc.errors()]}, status_code=422)


def fields(item, names):
    return {name: getattr(item, name) for name in names.split()}


def listing(db, query, offset=0):
    return db.scalars(query.order_by(query.column_descriptions[0]["entity"].created_at.desc())
                      .offset(max(0, offset)).limit(100)).all()


def asset(key, filename, mime, inline=False):
    path = path_for(key)
    if not path.is_file():
        raise HTTPException(404, "Artifact unavailable")
    return FileResponse(path, filename=filename, media_type=mime,
                        content_disposition_type="inline" if inline else "attachment")


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class PersonInput(BaseModel):
    full_name: str = Field(min_length=1, max_length=160, pattern=r"\S")
    reference_code: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=4000)
    archived: bool = False


class GroupInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    document_type: str = Field(default="unknown", max_length=80)
    pages: list[tuple[UUID, int]] = Field(min_length=1, max_length=100)


class Regroup(BaseModel):
    replaces: list[UUID] = Field(max_length=100)
    groups: list[GroupInput] = Field(min_length=1, max_length=100)
    translation: Literal["auto", "none"] = "auto"
    expected_revisions: dict[UUID, int] | None = None


class GroupSelection(BaseModel):
    id: UUID
    revision: int = Field(ge=1)


class ConfirmGroups(BaseModel):
    documents: list[GroupSelection] = Field(min_length=1, max_length=100)
    translation: Literal["auto", "always", "none"] = "auto"


class TranslationInput(BaseModel):
    verify: bool = os.getenv("VERIFY", "").lower() in {"1", "true", "yes", "on"}


class QueueTranslationInput(TranslationInput):
    layout_template_id: UUID | None = None


class HighlightEdit(BaseModel):
    id: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=3000, pattern=re.compile(r"^[^\x00-\x1f\ud800-\udfff\ufffe\uffff]+\Z"))
    confirmed: bool = False


class HighlightEdits(BaseModel):
    edits: list[HighlightEdit] = Field(min_length=1, max_length=500)


class ProfileExtractionInput(BaseModel):
    documents: list[GroupSelection] = Field(min_length=1, max_length=100)


class FactReview(BaseModel):
    status: Literal["PROPOSED", "CONFIRMED", "DISMISSED"]
    value: str | None = Field(default=None, min_length=1, max_length=1000, pattern=r"\S")


class TemplateInput(BaseModel):
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")


class Review(BaseModel):
    status: str = Field(pattern="^(UNREVIEWED|IN_REVIEW|APPROVED|CORRECTION_REQUIRED)$")
    notes: str = Field(default="", max_length=4000)


class ExportInput(BaseModel):
    documents: list[UUID] | None = Field(default=None, max_length=500)


class IdentifyInput(TranslationInput):
    uploads: list[UUID] = Field(min_length=1, max_length=10)
    single: bool = False
    auto: bool = True


@api.get("/schema")
def schema(user=auth_dep):
    return app.openapi()


@api.post("/auth/login")
def login(body: Login, request: Request, response: Response, db=db_dep):
    same_origin(request)
    user = authenticate(db, body.username.strip().lower(), body.password,
                        request.client.host if request.client else "unknown")
    issue_session(db, user, response)
    return fields(user, "id username display_name role")


@api.post("/auth/logout")
def logout(request: Request, response: Response, user=auth_dep, db=db_dep):
    current = find_session(db, request.cookies.get(COOKIE))
    if current is None:
        raise HTTPException(401, "Sign in required")
    session, _ = current
    session.revoked_at = now()
    db.commit()
    for name in (COOKIE, CSRF_COOKIE):
        response.delete_cookie(name, secure=SECURE)
    return {"signed_out": True}


@api.get("/auth/me")
def me(user=auth_dep):
    return fields(user, "id username display_name role")


@api.get("/dashboard")
def dashboard(user=auth_dep, db=db_dep):
    workspace_ids = visible_people(user).with_only_columns(Person.id)
    document_ids = select(Document.id).where(Document.person_id.in_(workspace_ids),
                                             Document.deleted_at.is_(None))
    scoped_jobs = visible_jobs(user).with_only_columns(Job.id)
    states = dict(db.execute(select(Job.status, func.count()).where(Job.id.in_(scoped_jobs))
                             .group_by(Job.status)).all())
    tokens = db.execute(select(func.coalesce(func.sum(Usage.input_tokens), 0),
                               func.coalesce(func.sum(Usage.output_tokens), 0))
                        .where(Usage.job_id.in_(scoped_jobs))).one()
    return {
        "people": db.scalar(select(func.count()).select_from(workspace_ids.subquery())),
        "documents": db.scalar(select(func.count()).select_from(document_ids.subquery())),
        "queued": states.get("QUEUED", 0) + states.get("RETRY_SCHEDULED", 0),
        "running": states.get("RUNNING", 0),
        "failed": states.get("FAILED", 0),
        "translations": db.scalar(select(func.count()).select_from(Translation)
                                  .where(Translation.document_id.in_(document_ids))),
        "awaiting_review": db.scalar(select(func.count()).select_from(Document).where(
            Document.id.in_(document_ids), Document.grouping_status == "REVIEW_REQUIRED")),
        "input_tokens": tokens[0],
        "output_tokens": tokens[1],
    }


@api.get("/settings")
def settings(user=auth_dep):
    return {"verification_default": TranslationInput().verify,
            "timezone": os.getenv("DISPLAY_TIMEZONE", "Asia/Kathmandu"),
            "max_upload_bytes": MAX_BYTES}


@api.get("/people")
def people(offset: int = 0, search: str = Query("", max_length=160), sort: str = "recent",
           archived: bool | None = None, user=auth_dep, db=db_dep):
    query = visible_people(user)
    if search.strip():
        term = search.strip()
        query = query.where(or_(Person.full_name.icontains(term, autoescape=True),
                                Person.reference_code.icontains(term, autoescape=True)))
    if archived is not None:
        query = query.where(Person.archived_at.is_not(None) if archived else Person.archived_at.is_(None))
    order = Person.full_name.asc() if sort == "name" else Person.updated_at.desc()
    rows = db.scalars(query.order_by(order, Person.id).offset(max(0, offset)).limit(100)).all()
    return [fields(p, "id full_name reference_code created_at updated_at archived_at") for p in rows]


@api.post("/people", status_code=201)
def create_person(body: PersonInput, user=auth_dep, db=db_dep):
    person = Person(created_by=user.id, full_name=body.full_name.strip(),
                    reference_code=body.reference_code, notes=body.notes)
    db.add(person)
    db.flush()
    db.add(Audit(user_id=user.id, action="create_person", resource_id=person.id))
    db.commit()
    return fields(person, "id full_name reference_code")


@api.get("/people/{person_id}")
def get_person(person_id: UUID, user=auth_dep, db=db_dep):
    return fields(person_for(db, user, person_id),
                  "id full_name reference_code notes archived_at created_at created_by")


@api.patch("/people/{person_id}")
def edit_person(person_id: UUID, body: PersonInput, user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id, lock=True)
    person.full_name, person.reference_code, person.notes = body.full_name.strip(), body.reference_code, body.notes
    person.archived_at = now() if body.archived else None
    db.add(Audit(user_id=user.id, action="edit_person", resource_id=person.id))
    db.commit()
    return fields(person, "id full_name reference_code notes archived_at")


@api.delete("/people/{person_id}", status_code=204)
def delete_person(person_id: UUID, user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id, lock=True)
    person.deleted_at = now()
    db.add(Audit(user_id=user.id, action="delete_person", resource_id=person.id))
    db.commit()


@api.get("/people/{person_id}/uploads")
def uploads(person_id: UUID, offset: int = 0, user=auth_dep, db=db_dep):
    person_for(db, user, person_id)
    return [fields(row, "id original_filename mime_type page_count file_size created_at")
            for row in listing(db, select(Upload).where(Upload.person_id == person_id), offset)]


@api.post("/people/{person_id}/uploads", status_code=202)
def upload(person_id: UUID, files: list[UploadFile] = File(), single: bool = Form(False),
           auto: bool = Form(True), verify: bool = Form(False), reprocess: bool = Form(False),
           defer: bool = Form(False), user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id, lock=True)
    if person.archived_at or not 1 <= len(files) <= 10:
        raise HTTPException(422, "Select up to ten files in an active workspace")
    allocated, pages, duplicates, accepted = [], [], [], []
    try:
        for file in files:
            filename = Path((file.filename or "upload").replace(chr(92), "/")).name[:240]
            try:
                key, mime, count, size, sha = save_stream(file.file)
            except Exception:
                raise HTTPException(422, "Unsupported, damaged or oversized upload") from None
            allocated.append(key)
            row = db.scalar(select(Upload).where(Upload.person_id == person.id, Upload.sha256 == sha))
            if row:
                path_for(key).unlink()
                allocated.remove(key)
                duplicates.append(fields(row, "id original_filename"))
                if not reprocess:
                    continue
            else:
                row = Upload(person_id=person.id, uploaded_by=user.id, original_filename=filename,
                             storage_key=key, mime_type=mime, page_count=count, file_size=size, sha256=sha)
                db.add(row)
                db.flush()
            if row.id not in accepted:
                accepted.append(row.id)
            for number in range(1, count + 1):
                page = [str(row.id), number]
                if page not in pages:
                    pages.append(page)
        if len(pages) > 100:
            raise HTTPException(422, "Upload batch exceeds 100 pages")
        job = queue(db, person.id, user.id, "segmentation",
                    {"pages": pages, "single": single, "auto": auto, "verify": verify}) if pages and not defer else None
        db.commit()
    except Exception:
        db.rollback()
        for key in allocated:
            path_for(key).unlink(missing_ok=True)
        raise
    return {"job_id": job.id if job else None, "duplicates": duplicates, "uploads": accepted}


@api.post("/people/{person_id}/identify", status_code=202)
def identify_uploads(person_id: UUID, body: IdentifyInput, user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id, lock=True)
    if person.archived_at or len(set(body.uploads)) != len(body.uploads):
        raise HTTPException(422, "Invalid batch")
    pages = []
    for identifier in body.uploads:
        row = db.get(Upload, identifier)
        if row is None or row.person_id != person.id:
            raise HTTPException(404, "Upload unavailable")
        pages.extend([str(row.id), number] for number in range(1, row.page_count + 1))
    if len(pages) > 100:
        raise HTTPException(422, "Upload batch exceeds 100 pages")
    payload = {"pages": pages, "single": body.single, "auto": body.auto, "verify": body.verify}
    pending = db.scalars(select(Job).where(
        Job.person_id == person.id, Job.job_type == "segmentation",
        Job.status.in_(["QUEUED", "RUNNING", "RETRY_SCHEDULED"]),
    )).all()
    job = next((item for item in pending if item.payload == payload), None)
    if job is None:
        job = queue(db, person.id, user.id, "segmentation", payload)
    db.commit()
    return {"job_id": job.id}


@api.get("/uploads/{upload_id}/download")
def original(upload_id: UUID, user=auth_dep, db=db_dep):
    row = resource_for(db, user, Upload, upload_id)
    return asset(row.storage_key, row.original_filename, row.mime_type)


@api.get("/uploads/{upload_id}/pages/{number}")
def thumbnail(upload_id: UUID, number: int, user=auth_dep, db=db_dep):
    row = resource_for(db, user, Upload, upload_id)
    if not 1 <= number <= row.page_count:
        raise HTTPException(404, "Page unavailable")
    return Response(render_page(path_for(row.storage_key), row.mime_type, number - 1, 700),
                    media_type="image/jpeg")


@api.get("/people/{person_id}/documents")
def documents(person_id: UUID, offset: int = 0, user=auth_dep, db=db_dep):
    person_for(db, user, person_id)
    query = select(Document).where(Document.person_id == person_id, Document.deleted_at.is_(None))
    result = []
    for row in listing(db, query, offset):
        pages = snapshot(db, row.id)
        latest = db.scalar(select(Translation).where(Translation.document_id == row.id)
                           .order_by(Translation.version.desc()).limit(1))
        latest_job = db.scalar(select(Job).where(Job.document_id == row.id, Job.job_type == "translation")
                               .order_by(Job.created_at.desc()).limit(1))
        result.append(fields(row, "id title document_type grouping_status revision created_at archived_at") |
                      {"pages": pages,
                       "translation_preferences": grouping_preferences(db, row, pages, TranslationInput().verify)
                       if row.grouping_status == "REVIEW_REQUIRED" else None,
                       "latest": fields(latest, "id version review_status source_revision") if latest else None,
                       "processing": latest_job.status if latest_job else None})
    return result


@api.post("/documents/{document_id}/archive")
def archive_document(document_id: UUID, user=auth_dep, db=db_dep):
    row = resource_for(db, user, Document, document_id)
    person_for(db, user, row.person_id, lock=True)
    row.archived_at = now() if row.archived_at is None else None
    db.add(Audit(user_id=user.id, action="toggle_archive_document", resource_id=row.id))
    db.commit()
    return fields(row, "id archived_at")


@api.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: UUID, user=auth_dep, db=db_dep):
    row = resource_for(db, user, Document, document_id)
    person_for(db, user, row.person_id, lock=True)
    row.deleted_at = now()
    db.add(Audit(user_id=user.id, action="delete_document", resource_id=row.id))
    db.commit()


@api.post("/people/{person_id}/group")
def regroup(person_id: UUID, body: Regroup, user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id, lock=True)
    if person.archived_at:
        raise HTTPException(409, "Restore the workspace before confirming grouping")
    if len(set(body.replaces)) != len(body.replaces):
        raise HTTPException(422, "Duplicate document selection")
    replaced = [resource_for(db, user, Document, item) for item in body.replaces]
    if any(row.person_id != person_id for row in replaced):
        raise HTTPException(404, "Document unavailable")
    if any(row.archived_at or row.grouping_status == "SUPERSEDED" for row in replaced):
        raise HTTPException(409, "Select active document groups")
    if body.expected_revisions is not None and body.expected_revisions != {row.id: row.revision for row in replaced}:
        raise HTTPException(409, "Grouping changed. Reopen the editor to inspect the latest pages")
    selected = [page for group in body.groups for page in group.pages]
    validate_pages(db, person, selected)
    previous_pages = [snapshot(db, row.id) for row in replaced]
    previous = {tuple(page) for pages in previous_pages for page in pages}
    if previous and not previous.issubset({(str(key), number) for key, number in selected}):
        raise HTTPException(422, "Include every page from the replaced documents")
    prior_options = [({tuple(page) for page in pages}, row.grouping_status,
                      grouping_preferences(db, row, pages, TranslationInput().verify))
                     for row, pages in zip(replaced, previous_pages)]
    results, jobs = [], []
    for index, group in enumerate(body.groups):
        pages = [[str(upload_id), number] for upload_id, number in group.pages]
        assigned = {tuple(page) for page in pages}
        contributors = [(status, options) for source, status, options in prior_options if source & assigned]
        preferences = {"auto": bool(contributors) and all(options["auto"] for _, options in contributors),
                       "verify": any(options["verify"] for _, options in contributors)
                       if contributors else TranslationInput().verify}
        changed = index >= len(replaced) or pages != previous_pages[index]
        if index < len(replaced):
            row = replaced[index]
            if changed:
                db.execute(delete(SourcePage).where(SourcePage.document_id == row.id))
                row.revision += 1
        else:
            row = Document(person_id=person_id)
            db.add(row)
        row.title, row.document_type = group.title, group.document_type
        row.grouping_status = "CONFIRMED"
        row.classification_metadata = {"source": "manual_grouping", "translation_preferences": preferences}
        db.flush()
        if changed:
            write_pages(db, row, group.pages)
        if (body.translation == "auto" and preferences["auto"]
                and any(status == "REVIEW_REQUIRED" for status, _ in contributors)):
            jobs.append(translation_after_confirmation(db, row, user.id, preferences["verify"]).id)
        results.append(row.id)
    for row in replaced[len(results):]:
        row.grouping_status = "SUPERSEDED"
    db.add(Audit(user_id=user.id, action="regroup_documents", resource_id=person.id))
    db.commit()
    return {"documents": results, "jobs": jobs}


def translation_after_confirmation(db, document, user_id, verify):
    existing = pending_translation(db, document.id)
    if existing and existing.payload["revision"] != document.revision:
        raise HTTPException(409, "An earlier grouping is still being translated")
    return existing or translate(db, document, user_id, verify)


@api.post("/people/{person_id}/confirm-grouping")
def confirm_grouping(person_id: UUID, body: ConfirmGroups, user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id, lock=True)
    if person.archived_at:
        raise HTTPException(409, "Restore the workspace before confirming grouping")
    identifiers = {item.id for item in body.documents}
    if len(identifiers) != len(body.documents):
        raise HTTPException(422, "Duplicate document selection")
    rows = {row.id: row for row in db.scalars(select(Document).where(
        Document.person_id == person_id, Document.id.in_(identifiers), Document.deleted_at.is_(None),
    ))}
    if rows.keys() != identifiers:
        raise HTTPException(404, "Document unavailable")
    jobs = []
    for item in body.documents:
        row = rows[item.id]
        if (row.revision != item.revision or row.archived_at
                or row.grouping_status not in {"REVIEW_REQUIRED", "CONFIRMED"}):
            raise HTTPException(409, "Grouping changed or is unavailable. Refresh and inspect it again")
        if row.grouping_status == "CONFIRMED":
            continue
        pages = snapshot(db, row.id)
        validate_pages(db, person, [(UUID(upload_id), number) for upload_id, number in pages])
        if not pages:
            raise HTTPException(409, "Grouping contains no pages")
        preferences = grouping_preferences(db, row, pages, TranslationInput().verify)
        row.grouping_status = "CONFIRMED"
        row.classification_metadata = (row.classification_metadata or {}) | {"translation_preferences": preferences}
        db.add(Audit(user_id=user.id, action="confirm_grouping", resource_id=row.id))
        if body.translation == "always" or (body.translation == "auto" and preferences["auto"]):
            jobs.append(translation_after_confirmation(db, row, user.id, preferences["verify"]).id)
    db.commit()
    return {"documents": [item.id for item in body.documents], "jobs": jobs}


@api.get("/documents/{document_id}/preview")
def source_preview(document_id: UUID, user=auth_dep, db=db_dep):
    resource_for(db, user, Document, document_id)
    folder = TemporaryDirectory()
    path = Path(folder.name) / "source.pdf"
    try:
        source_pdf(db, snapshot(db, document_id), path)
        return FileResponse(path, media_type="application/pdf", background=BackgroundTask(folder.cleanup))
    except BaseException:
        folder.cleanup()
        raise


@api.post("/documents/{document_id}/translate", status_code=202)
def queue_translation(document_id: UUID, body: QueueTranslationInput, user=auth_dep, db=db_dep):
    document = resource_for(db, user, Document, document_id)
    person = person_for(db, user, document.person_id, lock=True)
    db.refresh(document)
    if document.grouping_status != "CONFIRMED" or document.archived_at or document.deleted_at or person.archived_at:
        raise HTTPException(409, "Confirm grouping before translation")
    if pending_translation(db, document.id):
        raise HTTPException(409, "Translation already pending")
    template_id = body.layout_template_id
    if template_id is not None:
        template = db.get(LayoutTemplate, template_id)
        if template is None or template.owner_id != person.created_by or template.approval_status != "APPROVED":
            raise HTTPException(404, "Translation template unavailable")
        if template.document_type != document.document_type.strip().lower()[:80]:
            raise HTTPException(409, "Select a template for this document type")
    job = translate(db, document, user.id, body.verify, template_id)
    db.commit()
    return {"id": job.id}


def translation_for(db, user, identifier):
    row = db.get(Translation, identifier)
    if not row:
        raise HTTPException(404, "Translation unavailable")
    resource_for(db, user, Document, row.document_id)
    return row


@api.get("/people/{person_id}/profile")
def person_profile(person_id: UUID, user=auth_dep, db=db_dep):
    person_for(db, user, person_id)
    return {"sections": profile_sections(db, person_id), "extractions": list(extraction_states(db, person_id).values())}


@api.post("/people/{person_id}/profile/extractions", status_code=202)
def queue_profile_extractions(person_id: UUID, body: ProfileExtractionInput, user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id, lock=True)
    if person.archived_at:
        raise HTTPException(409, "Restore the workspace before extracting profile facts")
    identifiers = {item.id for item in body.documents}
    if len(identifiers) != len(body.documents):
        raise HTTPException(422, "Duplicate document selection")
    rows = {row.id: row for row in db.scalars(select(Document).where(
        Document.person_id == person_id, Document.id.in_(identifiers), Document.deleted_at.is_(None),
    ))}
    if rows.keys() != identifiers:
        raise HTTPException(404, "Document unavailable")
    existing = extraction_states(db, person_id, identifiers)
    jobs = []
    for item in body.documents:
        row = rows[item.id]
        if row.revision != item.revision or row.archived_at or row.grouping_status != "CONFIRMED":
            raise HTTPException(409, "Select the current revision of a confirmed document")
        prior = existing.get((row.id, row.revision))
        if prior and prior["status"] in (*PENDING_JOB_STATUSES, "SUCCEEDED"):
            continue
        pages = snapshot(db, row.id)
        if not pages:
            raise HTTPException(409, "Document contains no source pages")
        jobs.append(queue(db, person.id, user.id, "profile", {"revision": row.revision, "pages": pages}, row).id)
    db.commit()
    return {"jobs": jobs}


@api.post("/people/{person_id}/profile/facts/{identifier}/review")
def review_fact(person_id: UUID, identifier: UUID, body: FactReview, user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id, lock=True)
    row = db.execute(profile_query(person_id).where(ProfileFact.id == identifier)).first()
    if row is None:
        raise HTTPException(404, "Profile fact unavailable")
    if person.archived_at:
        raise HTTPException(409, "Restore the workspace before reviewing profile facts")
    fact, _, _ = row
    if body.value is not None:
        if body.value.strip() != fact.value:
            fact.confirmed_from_translation_id = None
        fact.value = body.value.strip()
    if body.status != "CONFIRMED":
        fact.confirmed_from_translation_id = None
    fact.review_status, fact.reviewed_by, fact.reviewed_at = body.status, user.id, now()
    db.add(Audit(user_id=user.id, action="review_profile_fact", resource_id=fact.id))
    db.commit()
    return fields(fact, "id review_status") | {"value": with_ad_dates(fact.value)}


@api.get("/people/{person_id}/layout-templates")
def layout_templates(person_id: UUID, offset: int = 0, document_type: str | None = Query(None, max_length=80),
                     user=auth_dep, db=db_dep):
    person = person_for(db, user, person_id)
    query = select(LayoutTemplate).where(LayoutTemplate.owner_id == person.created_by, LayoutTemplate.approval_status == "APPROVED")
    if document_type is not None:
        query = query.where(LayoutTemplate.document_type == document_type.strip().lower()[:80])
    return [fields(row, "id name document_type version") for row in listing(db, query, offset)]


@api.post("/translations/{identifier}/layout-template")
def save_layout_template(identifier: UUID, body: TemplateInput, user=auth_dep, db=db_dep):
    translation = translation_for(db, user, identifier)
    document = resource_for(db, user, Document, translation.document_id)
    person = person_for(db, user, document.person_id, lock=True)
    db.refresh(document)
    db.refresh(translation, with_for_update=True)
    category = document.document_type.strip().lower()[:80]
    if (person.archived_at or document.deleted_at or document.archived_at or document.grouping_status != "CONFIRMED"
            or translation.review_status != "APPROVED" or translation.source_revision != document.revision
            or category in {"", "unknown"}):
        raise HTTPException(409, "Use an approved translation from the current grouping with a named document type")
    try:
        layout, digest = template_from(path_for(translation.docx_storage_key).read_bytes())
    except (ValueError, OSError):
        raise HTTPException(422, "Word document cannot be used as a reusable layout") from None
    db.scalar(select(User.id).where(User.id == person.created_by).with_for_update())
    family = (LayoutTemplate.owner_id == person.created_by, LayoutTemplate.document_type == category)
    name = body.name.strip()
    existing = db.scalar(select(LayoutTemplate).where(*family, LayoutTemplate.name == name, LayoutTemplate.layout_hash == digest))
    if existing:
        return fields(existing, "id name document_type version")
    version = (db.scalar(select(func.max(LayoutTemplate.version)).where(*family)) or 0) + 1
    template = LayoutTemplate(owner_id=person.created_by, document_type=category, name=name, version=version,
                              layout=layout, layout_hash=digest)
    db.add(template)
    db.flush()
    db.add(Audit(user_id=user.id, action="save_layout_template", resource_id=template.id))
    db.commit()
    return fields(template, "id name document_type version")


@api.get("/documents/{document_id}/translations")
def versions(document_id: UUID, user=auth_dep, db=db_dep):
    resource_for(db, user, Document, document_id)
    pending_previews = {payload.get("translation_id") for payload in db.scalars(
        select(Job.payload).where(Job.document_id == document_id, Job.job_type == "preview",
                                  Job.status.in_(PENDING_JOB_STATUSES))
    )}
    candidate, applied = aliased(LayoutTemplate), aliased(LayoutTemplate)
    query = (select(Translation, candidate.approval_status, func.coalesce(applied.version, candidate.version))
             .outerjoin(candidate, candidate.id == Translation.layout_candidate_id)
             .outerjoin(applied, applied.id == Translation.layout_template_id)
             .where(Translation.document_id == document_id).order_by(Translation.created_at.desc()).limit(100))
    return [fields(row, "id version source_revision correction_base_id review_status review_notes model verification_method "
                        "layout_template_id layout_status profile_status profile_conflicts created_at")
            | {"has_preview": bool(row.preview_storage_key), "preview_pending": str(row.id) in pending_previews,
               "layout_candidate_status": candidate_status,
               "layout_version": layout_version} for row, candidate_status, layout_version in db.execute(query)]


@api.get("/translations/{identifier}/download")
def translated_docx(identifier: UUID, for_edit: bool = False, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    filename = f"translation-v{row.version}.docx"
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    artifact = asset(row.docx_storage_key, filename, mime)
    if for_edit:
        try:
            data = editor_docx(artifact.path)
        except (ValueError, OSError):
            raise HTTPException(422, "Word document could not be prepared for editing") from None
        if data is not None:
            return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
    return artifact


@api.get("/translations/{identifier}/preview")
def translated_pdf(identifier: UUID, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    if not row.preview_storage_key:
        raise HTTPException(404, "Preview unavailable")
    return asset(row.preview_storage_key, f"translation-v{row.version}.pdf", "application/pdf", True)


@api.post("/translations/{identifier}/preview", status_code=202)
def queue_preview(identifier: UUID, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    document = resource_for(db, user, Document, row.document_id)
    person_for(db, user, document.person_id, lock=True)
    if row.preview_storage_key:
        raise HTTPException(409, "Preview is already available")
    prior = db.scalars(select(Job).where(
        Job.document_id == document.id, Job.job_type == "preview",
        Job.status.in_(["QUEUED", "RUNNING", "RETRY_SCHEDULED", "CANCEL_REQUESTED"]),
    )).all()
    if any(job.payload.get("translation_id") == str(row.id) for job in prior):
        raise HTTPException(409, "Preview already pending")
    job = queue(db, document.person_id, user.id, "preview", {"translation_id": str(row.id)}, document)
    db.commit()
    return {"id": job.id}


@api.post("/documents/{document_id}/corrected-translation", status_code=201)
def corrected_translation(document_id: UUID, file: UploadFile = File(),
                          base_version_id: UUID | None = Form(None), user=auth_dep, db=db_dep):
    document = resource_for(db, user, Document, document_id)
    base = translation_for(db, user, base_version_id) if base_version_id is not None else None
    if base is not None and base.document_id != document.id:
        raise HTTPException(404, "Base translation unavailable")
    return save_corrected_translation(db, user, document, base, file.file.read(MAX_BYTES + 1), allow_archived=True)


def editable_translation(db, user, document, base, *, lock=False, allow_archived=False):
    person = person_for(db, user, document.person_id, lock=lock)
    if lock:
        db.refresh(document, with_for_update=True)
    if document.deleted_at or person.deleted_at:
        raise HTTPException(404, "Translation unavailable")
    if document.grouping_status != "CONFIRMED" or (not allow_archived and (document.archived_at or person.archived_at)):
        raise HTTPException(409, "Select an active, confirmed document")
    pages = snapshot(db, document.id)
    if base is not None and (base.source_revision != document.revision or base.source_pages != pages):
        raise HTTPException(409, "Select a translation of the current source revision as the base")
    return pages


def save_corrected_translation(db, user, document, base, data, *, deduplicate=False, allow_archived=False):
    pages = editable_translation(db, user, document, base, lock=True, allow_archived=allow_archived)
    try:
        validate_word(data)
        data = apply_ad_dates(data)
        validate_word(data)
    except (ValueError, OSError):
        raise HTTPException(422, "Invalid or unsupported Word document") from None
    latest = db.scalar(select(Translation).where(Translation.document_id == document.id)
                       .order_by(Translation.version.desc()).limit(1))
    if deduplicate and latest is not None and latest.correction_base_id == base.id:
        if same_word_contents(path_for(latest.docx_storage_key).read_bytes(), data):
            return fields(latest, "id version")
    version = latest.version if latest else 0
    key, path = allocate("translations")
    try:
        with path.open("xb") as stream:
            stream.write(data)
        row = Translation(document_id=document.id, version=version + 1,
                          source_revision=document.revision, source_pages=pages,
                          correction_base_id=base.id if base else None,
                          layout_candidate_id=db.scalar(select(Translation.layout_candidate_id).where(
                              Translation.document_id == document.id, Translation.source_revision == document.revision,
                              Translation.layout_candidate_id.is_not(None)).order_by(Translation.version.desc()).limit(1)),
                          model="manual", prompt_hash="", verification_enabled=False, docx_storage_key=key)
        db.add(row)
        db.flush()
        queue(db, document.person_id, user.id, "preview", {"translation_id": str(row.id)}, document)
        db.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return fields(row, "id version")


@api.get("/translations/{identifier}/highlights")
def list_highlights(identifier: UUID, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    try:
        data = path_for(row.docx_storage_key).read_bytes()
        validate_word(data)
        return highlight_list(data)
    except (ValueError, OSError):
        raise HTTPException(422, "Highlights could not be read") from None


def highlighted_changes(row, body):
    try:
        data = path_for(row.docx_storage_key).read_bytes()
        validate_word(data)
        result = apply_highlights(data, body.edits)
        validate_word(result)
        return result
    except (ValueError, OSError):
        raise HTTPException(422, "Highlight changes could not be applied") from None


@api.post("/translations/{identifier}/highlights/preview")
def preview_highlights(identifier: UUID, body: HighlightEdits, user=auth_dep, db=db_dep):
    from .worker import render_word_pdf

    row = translation_for(db, user, identifier)
    document = resource_for(db, user, Document, row.document_id)
    editable_translation(db, user, document, row)
    data = apply_ad_dates(highlighted_changes(row, body))
    db.rollback()
    if not live_previews.acquire(blocking=False):
        raise HTTPException(429, "The preview renderer is busy. Try the preview again shortly.")
    try:
        return Response(render_word_pdf(data), media_type="application/pdf")
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(503, "Edited preview is unavailable. You can still save the revision.") from None
    finally:
        live_previews.release()


@api.post("/translations/{identifier}/highlights", status_code=201)
def save_highlights(identifier: UUID, body: HighlightEdits, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    document = resource_for(db, user, Document, row.document_id)
    return save_corrected_translation(db, user, document, row, highlighted_changes(row, body), deduplicate=True)


def translation_corrections(db, person, document, row):
    try:
        return correction_matches(db, person, document, row)
    except (ValueError, OSError):
        raise HTTPException(422, "The Word versions could not be compared") from None


@api.get("/translations/{identifier}/corrections")
def list_corrections(identifier: UUID, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    document = resource_for(db, user, Document, row.document_id)
    person = person_for(db, user, document.person_id)
    result, _ = translation_corrections(db, person, document, row)
    return result


@api.post("/translations/{identifier}/corrections/{fact_id}/confirm")
def confirm_correction(identifier: UUID, fact_id: UUID, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    document = resource_for(db, user, Document, row.document_id)
    person = person_for(db, user, document.person_id, lock=True)
    db.refresh(document, with_for_update=True)
    if person.deleted_at or document.deleted_at:
        raise HTTPException(404, "Translation unavailable")
    _, matches = translation_corrections(db, person, document, row)
    if fact_id not in matches:
        raise HTTPException(409, "This correction no longer matches current profile evidence")
    fact, value, saved = matches[fact_id]
    if not saved:
        fact.value, fact.review_status = value, "CONFIRMED"
        fact.reviewed_by, fact.reviewed_at = user.id, now()
        fact.confirmed_from_translation_id = row.id
        db.add(Audit(user_id=user.id, action="confirm_docx_correction", resource_id=fact.id))
        db.commit()
    return fields(fact, "id review_status") | {"value": with_ad_dates(fact.value)}


@api.get("/translations/{identifier}/source")
def version_source(identifier: UUID, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    folder = TemporaryDirectory()
    path = Path(folder.name) / "source.pdf"
    try:
        source_pdf(db, row.source_pages, path)
        return FileResponse(path, media_type="application/pdf", background=BackgroundTask(folder.cleanup))
    except BaseException:
        folder.cleanup()
        raise


@api.post("/translations/{identifier}/review")
def review(identifier: UUID, body: Review, user=auth_dep, db=db_dep):
    row = translation_for(db, user, identifier)
    document = resource_for(db, user, Document, row.document_id)
    person = person_for(db, user, document.person_id, lock=True)
    db.refresh(document)
    db.refresh(row, with_for_update=True)
    if document.deleted_at or person.deleted_at:
        raise HTTPException(404, "Translation unavailable")
    row.review_status, row.review_notes = body.status, body.notes
    row.reviewed_by, row.reviewed_at = user.id, now()
    if body.status == "APPROVED":
        learn_approved_translation(db, person, document, row)
    db.add(Audit(user_id=user.id, action="review_translation", resource_id=row.id))
    db.commit()
    return fields(row, "id review_status review_notes")


def visible_jobs(user):
    return select(Job).where(Job.person_id.in_(visible_people(user).with_only_columns(Person.id)))


def job_fields(job):
    return fields(job, "id person_id document_id job_type status current_stage attempt_count "
                       "started_at completed_at error_code created_at")


@api.get("/jobs")
def jobs(person_id: UUID | None = None, status: str | None = None, offset: int = 0,
         user=auth_dep, db=db_dep):
    query = visible_jobs(user)
    if person_id:
        query = query.where(Job.person_id == person_id)
    if status:
        query = query.where(Job.status == status)
    return [job_fields(job) for job in listing(db, query, offset)]


def job_for(db, user, identifier, lock=False):
    query = visible_jobs(user).where(Job.id == identifier)
    job = db.scalar(query.with_for_update() if lock else query)
    if job is None:
        raise HTTPException(404, "Job unavailable")
    return job


@api.get("/jobs/{identifier}")
def get_job(identifier: UUID, user=auth_dep, db=db_dep):
    return job_fields(job_for(db, user, identifier))


@api.post("/jobs/{identifier}/retry", status_code=202)
def retry(identifier: UUID, user=auth_dep, db=db_dep):
    prior = job_for(db, user, identifier)
    person = person_for(db, user, prior.person_id, lock=True)
    prior = job_for(db, user, identifier, True)
    db.refresh(prior)
    if prior.status not in {"FAILED", "CANCELLED"}:
        raise HTTPException(409, "Job is not eligible for retry")
    document = db.get(Document, prior.document_id) if prior.document_id else None
    if prior.job_type in {"translation", "profile"}:
        if (not document or document.deleted_at or document.archived_at or person.archived_at
                or document.grouping_status != "CONFIRMED"):
            raise HTTPException(409, "Confirm grouping before translation")
        if prior.job_type == "translation":
            existing = pending_translation(db, document.id)
        else:
            if prior.payload["revision"] != document.revision:
                raise HTTPException(409, "Extract profile facts from the current grouping")
            state = extraction_states(db, person.id, [document.id]).get((document.id, document.revision))
            existing = state and state["status"] in (*PENDING_JOB_STATUSES, "SUCCEEDED")
    else:
        existing = db.scalar(select(Job).where(
            Job.person_id == prior.person_id, Job.job_type == prior.job_type,
            Job.status.in_(PENDING_JOB_STATUSES),
        ).limit(1))
    if existing:
        raise HTTPException(409, "A job of this type is already pending")
    job = queue(db, prior.person_id, user.id, prior.job_type, dict(prior.payload), document)
    db.commit()
    return job_fields(job)


@api.post("/jobs/{identifier}/cancel")
def cancel(identifier: UUID, user=auth_dep, db=db_dep):
    job = job_for(db, user, identifier, True)
    if job.status == "RUNNING":
        job.status = "CANCEL_REQUESTED"
    elif job.status in {"QUEUED", "RETRY_SCHEDULED"}:
        job.status, job.completed_at = "CANCELLED", now()
    else:
        raise HTTPException(409, "Job is not cancellable")
    db.commit()
    return job_fields(job)


@api.post("/people/{person_id}/export", status_code=202)
def queue_export(person_id: UUID, body: ExportInput, user=auth_dep, db=db_dep):
    person_for(db, user, person_id)
    query = select(Document.id).where(Document.person_id == person_id, Document.deleted_at.is_(None),
                                      Document.grouping_status != "SUPERSEDED")
    if body.documents is not None:
        query = query.where(Document.id.in_(body.documents))
    document_ids = db.scalars(query).all()
    if body.documents is not None and set(document_ids) != set(body.documents):
        raise HTTPException(404, "Document unavailable")
    chosen = []
    for document_id in document_ids:
        row = db.scalar(select(Translation.id).where(Translation.document_id == document_id)
                        .order_by(Translation.version.desc()).limit(1))
        if row:
            chosen.append(str(row))
    if not chosen:
        raise HTTPException(409, "No translations are available")
    job = queue(db, person_id, user.id, "export", {"translations": chosen})
    db.commit()
    return job_fields(job)


@api.get("/jobs/{identifier}/download")
def export_download(identifier: UUID, user=auth_dep, db=db_dep):
    job = job_for(db, user, identifier)
    if job.status != "SUCCEEDED" or not job.artifact_key:
        raise HTTPException(404, "Export unavailable")
    for item in job.payload["translations"]:
        translation_for(db, user, UUID(item))
    return asset(job.artifact_key, "translations.zip", "application/zip")


def notification_query(user):
    return select(Notification).where(Notification.user_id == user.id,
                                      Notification.job_id.in_(visible_jobs(user).with_only_columns(Job.id)))


def notification_fields(row):
    return fields(row, "id job_id title read_at created_at")


@api.get("/notifications")
def notifications(offset: int = 0, user=auth_dep, db=db_dep):
    return [notification_fields(row) for row in listing(db, notification_query(user), offset)]


@api.post("/notifications/read-all")
def read_all_notifications(user=auth_dep, db=db_dep):
    ids = notification_query(user).with_only_columns(Notification.id)
    db.execute(update(Notification).where(Notification.id.in_(ids), Notification.read_at.is_(None))
               .values(read_at=now()))
    db.commit()
    return {"read": True}


@api.post("/notifications/{identifier}/read")
def read_notification(identifier: UUID, user=auth_dep, db=db_dep):
    row = db.scalar(notification_query(user).where(Notification.id == identifier))
    if not row:
        raise HTTPException(404, "Notification unavailable")
    row.read_at = now()
    db.commit()
    return notification_fields(row)


def event_snapshot(token):
    with Session() as db:
        result = find_session(db, token)
        if result is None:
            return None
        _, user = result
        return [notification_fields(row) for row in listing(db, notification_query(user))]


@api.get("/events")
async def events(request: Request):
    token = request.cookies.get(COOKIE)
    initial = await asyncio.to_thread(event_snapshot, token)
    if initial is None:
        raise HTTPException(401, "Sign in required")

    async def stream():
        previous = json.dumps(initial, default=str)
        yield f"data: {previous}\n\n"
        while not await request.is_disconnected():
            await asyncio.sleep(5)
            entries = await asyncio.to_thread(event_snapshot, token)
            if entries is None:
                return
            payload = json.dumps(entries, default=str)
            yield f"data: {payload}\n\n" if payload != previous else ": heartbeat\n\n"
            previous = payload

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Content-Encoding": "identity"})


@api.get("/usage")
def usage(offset: int = 0, user=auth_dep, db=db_dep):
    query = select(Usage).join(Job, Job.id == Usage.job_id)
    if user.role != "admin":
        query = query.where(Job.requested_by == user.id)
    return [fields(row, "id job_id model operation input_tokens output_tokens cached_input_tokens reasoning_tokens "
                        "attempt_number processing_duration_ms created_at")
            for row in listing(db, query, offset)]


@api.get("/audit")
def audit(offset: int = 0, user=auth_dep, db=db_dep):
    if user.role != "admin":
        raise HTTPException(403, "Administrator access required")
    return [fields(row, "id user_id action resource_id created_at")
            for row in listing(db, select(Audit), offset)]


@api.get("/health/live")
def live():
    return {"status": "ok"}


@api.get("/health/ready")
def ready(db=db_dep):
    from .worker import celery

    try:
        db.execute(text("SELECT 1 FROM users LIMIT 1"))
        redis.ping()
        replies = celery.control.ping(timeout=1.0)
        names = {name.split("@")[0] for reply in replies for name in reply}
        if not {"documents", "provider"}.issubset(names):
            raise RuntimeError("Worker unavailable")
    except Exception:
        raise HTTPException(503, "Database, broker or worker unavailable") from None
    return {"status": "ready"}


app.include_router(api)
