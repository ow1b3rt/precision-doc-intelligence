import hashlib
import logging
import os
import random
import subprocess
import tempfile
import threading
import time
from argparse import Namespace
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from celery import Celery
from openai import APIStatusError, OpenAI
from sqlalchemy import func, or_, select, update

import main as engine
from date_rules import calendar_instructions
from .db import Document, Job, LayoutTemplate, Notification, Person, ProfileFact, Session, Translation, Upload, Usage, User, now
from .editor_docx import compatible_docx
from .formats import source_signature
from .layouts import find_format, layout_family, layout_instructions, remember_layout, standardize
from .profiles import (ARTIFACT, Extraction, artifact_instructions, compare_facts, comparison_context, confirmed_references,
                       extract_profile, extraction_states, profile_facts)
from .quality import PROMPT as REGION_PROMPT, verification_regions
from .segmentation import Assignment, BOUNDARY_INSTRUCTIONS, Boundary, segment
from .storage import allocate, path_for, render_page, source_pdf, validate_word
from .workspaces import PENDING_JOB_STATUSES, legacy_automation, queue, translate, write_pages

log = logging.getLogger(__name__)
celery = Celery("documents", broker=os.getenv("REDIS_URL", "redis://localhost:6379/0"))
celery.conf.update(
    task_ignore_result=True, task_acks_late=True, worker_prefetch_multiplier=1,
    task_time_limit=int(os.getenv("JOB_TIMEOUT", "2400")),
    broker_connection_retry_on_startup=True,
)


def record_usage(db, job_id, attempt, records):
    for operation, model, usage, duration in records:
        if usage is not None:
            db.add(Usage(job_id=job_id, operation=operation, model=model, attempt_number=attempt,
                         input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                         cached_input_tokens=getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0,
                         reasoning_tokens=getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", None),
                         processing_duration_ms=int(duration * 1000)))


def identify(db, job, report_usage):
    pages = job.payload["pages"]
    person = db.get(Person, job.person_id)
    requester = db.get(User, job.requested_by)
    auto = job.payload["auto"] and legacy_automation(requester, person)
    if job.payload["single"]:
        groups = [Assignment("Uploaded document", "unknown", pages, False, {"source": "manual_override"})]
    else:
        prompt = (engine.ROOT / "prompts/document_segmentation.md").read_text(encoding="utf-8")
        default_model = os.getenv("OPENAI_MODEL") or engine.DEFAULT_MODEL
        model = os.getenv("SEGMENTATION_MODEL") or default_model
        review_model = os.getenv("SEGMENTATION_REVIEW_MODEL") or default_model
        detail = os.getenv("SEGMENTATION_DETAIL", "high").strip().lower()
        if detail not in {"low", "high"}:
            raise ValueError("SEGMENTATION_DETAIL must be low or high")

        def render(upload_id, number, maximum):
            upload = db.get(Upload, UUID(upload_id))
            return render_page(path_for(upload.storage_key), upload.mime_type, number - 1, maximum)

        with OpenAI(timeout=int(os.getenv("API_TIMEOUT", "900")), max_retries=0) as client:
            def request(content, schema, operation):
                selected_model = model if operation == "segmentation" else review_model
                instructions = BOUNDARY_INSTRUCTIONS if schema is Boundary else prompt
                started = time.monotonic()
                response = client.responses.parse(model=selected_model, instructions=instructions, store=False,
                                                  input=[{"role": "user", "content": content}], text_format=schema)
                report_usage(operation, response.model or selected_model, response.usage, time.monotonic() - started)
                return response.output_parsed

            groups = segment(pages, render, request, detail)
    for group in groups:
        document = Document(person_id=job.person_id, title=group.title, document_type=group.category,
                            classification_metadata=group.metadata | {"translation_preferences": {
                                "auto": auto, "verify": job.payload["verify"],
                            }},
                            grouping_status="REVIEW_REQUIRED" if group.review else "CONFIRMED")
        db.add(document)
        db.flush()
        write_pages(db, document, group.pages)
        if group.review:
            db.add(Notification(user_id=job.requested_by, job_id=job.id, title="Grouping needs review"))
        elif auto:
            translate(db, document, job.requested_by, job.payload["verify"])


def render_word_pdf(data):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        local = work / "translation.docx"
        local.write_bytes(data)
        subprocess.run(
            ["soffice", f"-env:UserInstallation={(work / 'profile').as_uri()}", "--headless",
             "--convert-to", "pdf", "--outdir", str(work), str(local)],
            check=True, timeout=90, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return local.with_suffix(".pdf").read_bytes()


def preview(source):
    pdf = render_word_pdf(source.read_bytes())
    key, target = allocate("previews")
    target.write_bytes(pdf)
    return key


class Cancelled(Exception):
    pass


def stage(identifier, attempt, name=None):
    with Session.begin() as db:
        values = {"heartbeat_at": now()}
        if name:
            values["current_stage"] = name
        changed = db.execute(update(Job).where(Job.id == identifier, Job.status == "RUNNING",
                                               Job.attempt_count == attempt).values(**values))
        if not changed.rowcount:
            raise Cancelled


def perform_translation(db, job, progress, report_usage):
    model = os.getenv("OPENAI_MODEL") or engine.DEFAULT_MODEL
    verification_model = os.getenv("VERIFICATION_MODEL") or model
    prompt = (engine.ROOT / "prompts/system.md").read_text(encoding="utf-8")
    document = db.get(Document, job.document_id)
    person = db.get(Person, job.person_id)
    family = layout_family(job.payload.get("document_type", document.document_type
                           if document.revision == job.payload["revision"] else "unknown"))
    owner_id = person.layout_owner_id
    template_id = job.payload.get("layout_template_id")
    template = db.get(LayoutTemplate, UUID(template_id)) if template_id else None
    if template_id and (template is None or template.owner_id != owner_id or template.approval_status != "APPROVED"):
        raise ValueError("Translation template unavailable")
    verify = job.payload["verify"]
    mode = os.getenv("VERIFICATION_MODE", "full").strip().lower()
    if verify and mode not in {"full", "targeted"}:
        raise ValueError("VERIFICATION_MODE must be full or targeted")
    prompt_material = prompt + "\n\n" + calendar_instructions()
    if verify:
        prompt_material += (engine.ROOT / "prompts/verify.md").read_text(encoding="utf-8")
        if mode == "targeted":
            prompt_material += REGION_PROMPT.read_text(encoding="utf-8")
    states = extraction_states(db, job.person_id, [job.document_id], excluding=job.id)
    existing = states.get((job.document_id, job.payload["revision"]))
    status = existing["status"] if existing is not None else None
    will_extract = status not in (*PENDING_JOB_STATUSES, "SUCCEEDED")
    references = confirmed_references(db, job)
    captured = None
    discrepancies = []
    if status == "SUCCEEDED":
        previous = db.scalars(select(ProfileFact).where(ProfileFact.job_id == existing["job_id"],
                                                       ProfileFact.review_status != "DISMISSED"))
        discrepancies = compare_facts(previous, references)

    def accept_artifact(data):
        nonlocal captured, discrepancies
        if data is not None:
            try:
                captured = profile_facts(Extraction.model_validate_json(data), job)
            except ValueError:
                return
            discrepancies = compare_facts(captured, references)

    draft_artifact = None
    if will_extract:
        instructions = artifact_instructions()
        prompt_material += instructions
        draft_artifact = (ARTIFACT, instructions, accept_artifact)
    with tempfile.TemporaryDirectory() as folder:
        source, output = Path(folder) / "source.pdf", Path(folder) / "translation.docx"
        source_pdf(db, job.payload["pages"], source, max_bytes=engine.MAX_PDF_BYTES)
        signature = source_signature(source) if template is None and family else None
        candidate = None
        if signature is not None:
            match, _ = find_format(db, owner_id, family, signature)
            if match is not None and match.approval_status == "APPROVED":
                template = match
        if template is not None:
            instructions = layout_instructions(template.layout)
            prompt += instructions
            prompt_material += instructions
        result = engine.run(Namespace(source=source, output=output, model=model,
                                      verify=verify, overwrite=False, keep_remote=False),
                            progress=progress, system_prompt=prompt, verification_model=verification_model,
                            report_usage=report_usage,
                            verification_plan=verification_regions if verify and mode == "targeted" else None,
                            draft_artifact=draft_artifact, review_context=lambda: comparison_context(discrepancies))
        progress("generating_preview")
        generated = output.read_bytes()
        validate_word(generated)
        generated, layout_status = standardize(generated, template.layout if template else None)
        key, path = allocate("translations")
        engine.save_docx(path, generated, False)
        try:
            preview_key = preview(path)
        except (OSError, ValueError, subprocess.SubprocessError):
            preview_key = None
        progress("finalizing")
        profile_status = "EXTRACTED" if captured is not None else None
        if will_extract and captured is None:
            # Serialize with standalone extraction requests before locking the document.
            person = db.scalar(select(Person).where(Person.id == job.person_id).with_for_update()
                               .execution_options(populate_existing=True))
            states = extraction_states(db, job.person_id, [job.document_id], excluding=job.id)
            prior = states.get((job.document_id, job.payload["revision"]))
            if prior is None or prior["status"] not in (*PENDING_JOB_STATUSES, "SUCCEEDED"):
                source_snapshot = {"revision": job.payload["revision"], "pages": job.payload["pages"]}
                db.refresh(document)
                if not (person.deleted_at or person.archived_at or document.deleted_at or document.archived_at):
                    queue(db, job.person_id, job.requested_by, "profile", source_snapshot, document)
                    profile_status = "FALLBACK_QUEUED"
        if template is None and signature is not None:
            db.refresh(document)
            if (not (document.deleted_at or document.archived_at) and document.grouping_status == "CONFIRMED"
                    and document.revision == job.payload["revision"] and layout_family(document.document_type) == family):
                recognized = remember_layout(db, owner_id, family, signature, generated)
                if recognized is not None and recognized.approval_status == "CANDIDATE":
                    candidate = recognized
        document = db.get(Document, job.document_id, with_for_update=True)
        version = db.scalar(select(func.max(Translation.version)).where(
            Translation.document_id == document.id)) or 0
        check = result.get("verification") if verify else None
        if captured is not None:
            db.add_all(captured)
        db.add(Translation(document_id=document.id, job_id=job.id, version=version + 1,
                           source_revision=job.payload["revision"], source_pages=job.payload["pages"],
                           model=result["usage"][0][0], verification_enabled=verify,
                           verification_method="full" if check == "completed" else check,
                           profile_status=profile_status, profile_conflicts=len(discrepancies),
                           layout_template_id=template.id if template else None, layout_status=layout_status,
                           layout_candidate_id=candidate.id if candidate else None,
                           prompt_hash=hashlib.sha256(prompt_material.encode()).hexdigest(),
                           docx_storage_key=key, preview_storage_key=preview_key))
        if verify:
            title = {"field_checks": "Printed numeric fields checked", "targeted": "Targeted verification completed"}
            db.add(Notification(user_id=job.requested_by, job_id=job.id,
                                title=title.get(check, "Verification completed")))


def perform_profile(db, job, report_usage):
    document = db.get(Document, job.document_id)
    if document.deleted_at or document.person_id != job.person_id:
        raise Cancelled
    model = os.getenv("PROFILE_MODEL") or os.getenv("OPENAI_MODEL") or engine.DEFAULT_MODEL
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "source.pdf"
        source_pdf(db, job.payload["pages"], source, max_bytes=engine.MAX_PDF_BYTES)
        if source.stat().st_size >= engine.MAX_PDF_BYTES:
            raise ValueError("Profile source exceeds the PDF input limit")
        logging.getLogger("openai").setLevel(logging.CRITICAL)
        with OpenAI(timeout=int(os.getenv("API_TIMEOUT", "900")), max_retries=0) as client:
            db.add_all(extract_profile(client, job, source, model, report_usage))


def export(db, job):
    from zipfile import ZIP_DEFLATED, ZipFile

    key, target = allocate("exports")
    try:
        with ZipFile(target, "x", ZIP_DEFLATED) as archive:
            for item in job.payload["translations"]:
                translation = db.get(Translation, UUID(item))
                document = db.get(Document, translation.document_id)
                if document.person_id != job.person_id or document.deleted_at:
                    raise ValueError("Unavailable document")
                safe = "".join(c if c.isalnum() or c in " _-" else "_" for c in document.title)
                source = path_for(translation.docx_storage_key)
                filename = f"{safe[:100]}_{str(document.id)[:8]}_v{translation.version}.docx"
                data = compatible_docx(source)
                if data is None:
                    archive.write(source, filename)
                else:
                    archive.writestr(filename, data)
        job.artifact_key = key
    except BaseException:
        target.unlink(missing_ok=True)
        raise


@celery.task(name="documents.process")
def process(identifier):
    identifier = UUID(identifier)
    with Session.begin() as db:
        job = db.get(Job, identifier, with_for_update=True)
        if not job or job.status not in {"QUEUED", "RETRY_SCHEDULED"}:
            return
        job.status = "RUNNING"
        job.attempt_count += 1
        job.started_at = job.heartbeat_at = now()
        job.current_stage = {"segmentation": "identifying_documents", "translation": "preparing_source",
                             "preview": "generating_preview", "export": "building_archive",
                             "profile": "extracting_profile"}[job.job_type]
        attempt = job.attempt_count

    stop = threading.Event()

    def heartbeat():
        while not stop.wait(15):
            try:
                stage(identifier, attempt)
            except Cancelled:
                return
            except Exception as exc:
                log.warning("job=%s heartbeat_failed error_type=%s", identifier, type(exc).__name__)

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    records = []

    def report_usage(*record):
        records.append(record)

    try:
        with Session.begin() as db:
            job = db.get(Job, identifier)
            person = db.get(Person, job.person_id)
            if person.deleted_at:
                raise Cancelled
            if job.job_type == "segmentation":
                identify(db, job, report_usage)
            elif job.job_type == "translation":
                perform_translation(db, job, lambda value: stage(identifier, attempt, value), report_usage)
            elif job.job_type == "profile":
                perform_profile(db, job, report_usage)
            elif job.job_type == "preview":
                row = db.get(Translation, UUID(job.payload["translation_id"]))
                source = path_for(row.docx_storage_key)
                validate_word(source.read_bytes())
                row.preview_storage_key = preview(source)
            else:
                export(db, job)
            # Lock and refresh only the state; do not overwrite dirty artifact fields.
            state = db.execute(select(Job.status, Job.attempt_count).where(Job.id == identifier)
                               .with_for_update()).one()
            if state != ("RUNNING", attempt):
                raise Cancelled
            job.status = "SUCCEEDED"
            job.current_stage = "completed"
            job.completed_at = now()
            record_usage(db, identifier, attempt, records)
            name = "Profile extraction" if job.job_type == "profile" else job.job_type.capitalize()
            db.add(Notification(user_id=job.requested_by, job_id=job.id, title=f"{name} completed"))
    except Exception as exc:
        with Session.begin() as db:
            job = db.get(Job, identifier, with_for_update=True)
            record_usage(db, identifier, attempt, records)
            if job.attempt_count != attempt or job.status not in {"RUNNING", "CANCEL_REQUESTED"}:
                return
            if isinstance(exc, Cancelled) or job.status == "CANCEL_REQUESTED":
                job.status = "CANCELLED"
            elif isinstance(exc, APIStatusError) and exc.status_code == 429 and attempt < job.max_attempts:
                job.status = "RETRY_SCHEDULED"
                job.available_at = now() + timedelta(seconds=2 ** attempt * 10 + random.uniform(0, 5))
                job.dispatched_at = None
            else:
                job.status = "FAILED"
                job.error_code = "PROCESSING_FAILED"
                db.add(Notification(user_id=job.requested_by, job_id=job.id,
                                    title="Verification failed" if job.current_stage == "verifying"
                                    else f"{job.job_type.capitalize()} failed"))
            if job.status in {"FAILED", "CANCELLED"}:
                job.completed_at = now()
            job.current_stage = job.status.lower()
            log.info("job=%s attempt=%d state=%s error_type=%s",
                     identifier, attempt, job.status, type(exc).__name__)
    finally:
        stop.set()
        thread.join(timeout=1)


@celery.task(name="documents.dispatch")
def dispatch():
    cutoff = now() - timedelta(minutes=3)
    with Session.begin() as db:
        stale = db.scalars(select(Job).where(
            Job.status.in_(["RUNNING", "CANCEL_REQUESTED"]), Job.heartbeat_at < cutoff
        ).with_for_update(skip_locked=True)).all()
        for job in stale:
            job.status = "CANCELLED" if job.status == "CANCEL_REQUESTED" else "FAILED"
            job.current_stage = job.status.lower()
            job.error_code = "WORKER_INTERRUPTED"
            job.completed_at = now()
            db.add(Notification(user_id=job.requested_by, job_id=job.id, title="Processing interrupted"))
        waiting = db.scalars(select(Job).where(
            Job.status.in_(["QUEUED", "RETRY_SCHEDULED"]), Job.available_at <= now(),
            or_(Job.dispatched_at.is_(None), Job.dispatched_at < cutoff),
        ).limit(100).with_for_update(skip_locked=True)).all()
        for job in waiting:
            channel = "provider" if job.job_type in {"segmentation", "translation", "profile"} else "documents"
            process.apply_async(args=[str(job.id)], queue=channel, retry=False)
            job.dispatched_at = now()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            dispatch()
        except Exception as exc:
            log.warning("dispatch_failed error_type=%s", type(exc).__name__)
        time.sleep(5)
