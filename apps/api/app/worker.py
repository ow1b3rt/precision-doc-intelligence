import base64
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
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select, update

import main as engine
from .db import Document, Job, Notification, Person, Session, Translation, Upload, Usage, now
from .storage import allocate, path_for, render_page, source_pdf, validate_word
from .workspaces import translate, write_pages

log = logging.getLogger(__name__)
celery = Celery("documents", broker=os.getenv("REDIS_URL", "redis://localhost:6379/0"))
celery.conf.update(
    task_ignore_result=True, task_acks_late=True, worker_prefetch_multiplier=1,
    task_time_limit=int(os.getenv("JOB_TIMEOUT", "2400")),
    broker_connection_retry_on_startup=True,
)


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str
    category: str
    pages: list[int]
    review: bool
    evidence: str
    front_back: bool


class Segments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    groups: list[Group]


def record_usage(db, job, operation, model, usage, duration=None):
    if usage:
        db.add(Usage(job_id=job.id, operation=operation, model=model,
                     input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                     cached_input_tokens=getattr(usage.input_tokens_details, "cached_tokens", 0) or 0,
                     processing_duration_ms=int(duration * 1000) if duration is not None else None))


def identify(db, job):
    pages = job.payload["pages"]
    single = job.payload["single"]
    groups = []
    if single:
        groups = [("Uploaded document", "unknown", pages, False, {"source": "manual_override"})]
    else:
        prompt = (engine.ROOT / "prompts/document_segmentation.md").read_text(encoding="utf-8")
        model = os.getenv("SEGMENTATION_MODEL") or os.getenv("OPENAI_MODEL") or engine.DEFAULT_MODEL
        with OpenAI(timeout=int(os.getenv("API_TIMEOUT", "900")), max_retries=0) as client:
            for start in range(0, len(pages), 8):
                batch = pages[start:start + 8]
                content = []
                for index, (upload_id, number) in enumerate(batch, 1):
                    upload = db.get(Upload, UUID(upload_id))
                    jpeg = render_page(path_for(upload.storage_key), upload.mime_type, number - 1, 1400)
                    content.extend([
                        {"type": "input_text", "text": f"Page {index}"},
                        {"type": "input_image", "detail": "high",
                         "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()},
                    ])
                started = time.monotonic()
                response = client.responses.parse(model=model, instructions=prompt, store=False,
                                                  input=[{"role": "user", "content": content}],
                                                  text_format=Segments)
                record_usage(db, job, "segmentation", response.model, response.usage, time.monotonic() - started)
                parsed = response.output_parsed
                covered = [page for group in parsed.groups for page in group.pages] if parsed else []
                if sorted(covered) != list(range(1, len(batch) + 1)):
                    groups.append(("Unclassified pages", "unknown", batch, True, {"source": "invalid_assignment"}))
                    continue
                for group in parsed.groups:
                    if group.pages:
                        edge = (start > 0 and 1 in group.pages) or (
                            start + len(batch) < len(pages) and len(batch) in group.pages
                        )
                        groups.append((group.title[:160] or "Untitled document",
                                       group.category[:80] or "unknown",
                                       [batch[i - 1] for i in group.pages], group.review or edge,
                                       {"front_back": group.front_back, "batch_edge": edge}))
    for title, category, assignments, review, metadata in groups:
        document = Document(person_id=job.person_id, title=title, document_type=category,
                            classification_metadata=metadata | {"translation_preferences": {
                                "auto": job.payload["auto"], "verify": job.payload["verify"],
                            }},
                            grouping_status="REVIEW_REQUIRED" if review else "CONFIRMED")
        db.add(document)
        db.flush()
        write_pages(db, document, assignments)
        if review:
            db.add(Notification(user_id=job.requested_by, job_id=job.id, title="Grouping needs review"))
        elif job.payload["auto"]:
            translate(db, document, job.requested_by, job.payload["verify"])


def preview(source):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        local = work / "translation.docx"
        local.write_bytes(source.read_bytes())
        subprocess.run(
            ["soffice", f"-env:UserInstallation={(work / 'profile').as_uri()}", "--headless",
             "--convert-to", "pdf", "--outdir", str(work), str(local)],
            check=True, timeout=90, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        key, target = allocate("previews")
        target.write_bytes(local.with_suffix(".pdf").read_bytes())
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


def perform_translation(db, job, progress):
    model = os.getenv("OPENAI_MODEL") or engine.DEFAULT_MODEL
    verification_model = os.getenv("VERIFICATION_MODEL") or model
    prompt = (engine.ROOT / "prompts/system.md").read_text(encoding="utf-8")
    verify = job.payload["verify"]
    prompt_material = prompt
    if verify:
        prompt_material += (engine.ROOT / "prompts/verify.md").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as folder:
        source, output = Path(folder) / "source.pdf", Path(folder) / "translation.docx"
        source_pdf(db, job.payload["pages"], source)
        result = engine.run(Namespace(source=source, output=output, model=model,
                                      verify=verify, overwrite=False, keep_remote=False),
                            progress=progress, system_prompt=prompt, verification_model=verification_model)
        progress("generating_preview")
        generated = output.read_bytes()
        validate_word(generated)
        key, path = allocate("translations")
        engine.save_docx(path, generated, False)
        try:
            preview_key = preview(path)
        except (OSError, ValueError, subprocess.SubprocessError):
            preview_key = None
        progress("finalizing")
        document = db.get(Document, job.document_id, with_for_update=True)
        version = db.scalar(select(func.max(Translation.version)).where(
            Translation.document_id == document.id)) or 0
        db.add(Translation(document_id=document.id, job_id=job.id, version=version + 1,
                           source_revision=job.payload["revision"], source_pages=job.payload["pages"],
                           model=result["usage"][0][0], verification_enabled=verify,
                           prompt_hash=hashlib.sha256(prompt_material.encode()).hexdigest(),
                           docx_storage_key=key, preview_storage_key=preview_key))
        for index, (reported_model, usage) in enumerate(result["usage"]):
            record_usage(db, job, "verification" if index else "translation", reported_model, usage,
                         result.get("duration") if len(result["usage"]) == 1 else None)
        if verify:
            db.add(Notification(user_id=job.requested_by, job_id=job.id, title="Verification completed"))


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
                archive.write(path_for(translation.docx_storage_key),
                              f"{safe[:100]}_{str(document.id)[:8]}_v{translation.version}.docx")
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
                             "preview": "generating_preview", "export": "building_archive"}[job.job_type]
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
    try:
        with Session.begin() as db:
            job = db.get(Job, identifier)
            person = db.get(Person, job.person_id)
            if person.deleted_at:
                raise Cancelled
            if job.job_type == "segmentation":
                identify(db, job)
            elif job.job_type == "translation":
                perform_translation(db, job, lambda value: stage(identifier, attempt, value))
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
            db.add(Notification(user_id=job.requested_by, job_id=job.id,
                                title=f"{job.job_type.capitalize()} completed"))
    except Exception as exc:
        with Session.begin() as db:
            job = db.get(Job, identifier, with_for_update=True)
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
            channel = "provider" if job.job_type in {"segmentation", "translation"} else "documents"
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
