from sqlalchemy import exists, func, select

from .db import Document, Person, Translation, User, now


def active_documents():
    return (Document.deleted_at.is_(None), Document.archived_at.is_(None),
            Document.grouping_status != "SUPERSEDED")


def current_versions(document):
    return (Translation.document_id == document.id, Translation.source_revision == document.revision)


def awaiting_review():
    latest_status = (select(Translation.review_status).where(*current_versions(Document))
                     .order_by(Translation.version.desc()).limit(1).scalar_subquery())
    return latest_status == "IN_REVIEW"


def select_assignee(db, role):
    # Serialize workload decisions for each role. Read counts after obtaining the locks.
    candidates = db.scalars(select(User).where(User.role == role, User.is_active.is_(True))
                            .order_by(User.id).with_for_update()).all()
    if not candidates:
        return None
    people = (Person.deleted_at.is_(None), Person.archived_at.is_(None))
    if role == "translator":
        completed = exists(select(Translation.id).where(*current_versions(Document),
                                                       Translation.review_status == "APPROVED"))
        has_documents = exists(select(Document.id).where(Document.person_id == Person.id,
                                                        *active_documents()).correlate(Person))
        workload = (select(Person.translator_id, func.count()).outerjoin(
            Document, (Document.person_id == Person.id) & ~completed & Document.deleted_at.is_(None)
            & Document.archived_at.is_(None) & (Document.grouping_status != "SUPERSEDED"))
            .where(*people, (Document.id.is_not(None) | ~has_documents)).group_by(Person.translator_id))
    else:
        workload = (select(Document.reviewer_id, func.count()).join(Person, Person.id == Document.person_id)
                    .where(*people, *active_documents(), awaiting_review()).group_by(Document.reviewer_id))
    counts = dict(db.execute(workload).all())
    chosen = min(candidates, key=lambda user: (counts.get(user.id, 0),
                                              user.last_assigned_at is not None, user.last_assigned_at, user.id))
    chosen.last_assigned_at = now()
    return chosen.id
