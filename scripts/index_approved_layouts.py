"""Learn source formats from already approved, current translations without provider calls."""

import argparse

from sqlalchemy import select

from apps.api.app.db import Document, Person, Session, Translation
from apps.api.app.layouts import learn_approved_translation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("Limit must be positive")

    with Session() as db:
        versions = db.execute(select(Translation.id, Person.id).join(Document, Document.id == Translation.document_id)
            .join(Person, Person.id == Document.person_id).where(
                Translation.review_status == "APPROVED", Translation.source_revision == Document.revision,
                Translation.layout_candidate_id.is_(None), Translation.layout_template_id.is_(None),
                Document.grouping_status == "CONFIRMED", Document.document_type.not_in(("", "unknown")),
                Document.deleted_at.is_(None), Document.archived_at.is_(None),
                Person.deleted_at.is_(None), Person.archived_at.is_(None),
            ).order_by(Translation.reviewed_at.desc(), Translation.id).limit(args.limit)).all()

    indexed = 0
    for version_id, person_id in versions:
        with Session.begin() as db:
            person = db.get(Person, person_id, with_for_update=True)
            version = db.get(Translation, version_id, with_for_update=True)
            if person is None or version is None or version.review_status != "APPROVED" or version.layout_candidate_id is not None:
                continue
            document = db.get(Document, version.document_id)
            if document and document.person_id == person.id:
                learn_approved_translation(db, person, document, version)
                indexed += version.layout_candidate_id is not None
    print(f"Examined {len(versions)} approved translations. Indexed {indexed} reusable format associations.")


if __name__ == "__main__":
    main()
