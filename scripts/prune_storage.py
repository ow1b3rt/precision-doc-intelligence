import argparse
import os
import time
from datetime import timedelta

from sqlalchemy import delete, select

from apps.api.app import storage
from apps.api.app.db import Document, Job, Notification, Person, Session, SourcePage, Translation, Upload, Usage, now

ACTIVE_JOBS = ("QUEUED", "RUNNING", "RETRY_SCHEDULED", "CANCEL_REQUESTED")


def erase_person(db, person):
    jobs = select(Job.id).where(Job.person_id == person.id)
    pending = db.scalar(jobs.where(Job.status.in_(ACTIVE_JOBS)).limit(1))
    if pending:
        return False
    documents = select(Document.id).where(Document.person_id == person.id)
    db.execute(delete(Notification).where(Notification.job_id.in_(jobs)))
    db.execute(delete(Usage).where(Usage.job_id.in_(jobs)))
    db.execute(delete(Translation).where(Translation.document_id.in_(documents)))
    db.execute(delete(SourcePage).where(SourcePage.document_id.in_(documents)))
    db.execute(delete(Job).where(Job.person_id == person.id))
    db.execute(delete(Document).where(Document.person_id == person.id))
    db.execute(delete(Upload).where(Upload.person_id == person.id))
    db.delete(person)
    return True


def collect(retention_days, apply):
    cutoff = now() - timedelta(days=retention_days)
    with Session.begin() as db:
        people = db.scalars(select(Person).where(Person.deleted_at < cutoff)
                            .with_for_update(skip_locked=True)).all()
        count = sum(erase_person(db, person) for person in people) if apply else len(people)
    threshold = time.time() - 86400
    with Session() as db:
        references = {
            "originals": set(db.scalars(select(Upload.storage_key))),
            "translations": set(db.scalars(select(Translation.docx_storage_key))),
            "previews": set(db.scalars(select(Translation.preview_storage_key))),
            "exports": set(db.scalars(select(Job.artifact_key))),
            "temporary": set(),
        }
        orphans = 0
        for area, keys in references.items():
            for candidate in (storage.ROOT / area).glob("*"):
                key = f"{area}/{candidate.name}"
                try:
                    target = storage.path_for(key)
                except ValueError:
                    continue
                if target != candidate or not target.is_file() or target.stat().st_mtime > threshold or key in keys:
                    continue
                orphans += 1
                if apply:
                    target.unlink(missing_ok=True)
    return count, orphans


def main():
    parser = argparse.ArgumentParser(description="Purge expired soft-deleted workspaces and old orphan artifacts")
    parser.add_argument("--days", type=int, default=int(os.getenv("DELETED_PERSON_RETENTION_DAYS", "30")))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.days < 1:
        parser.error("Retention must be at least one day.")
    people, artifacts = collect(args.days, args.apply)
    print(f"{'Purged' if args.apply else 'Candidates'} | workspaces={people} artifacts={artifacts}")


if __name__ == "__main__":
    main()
