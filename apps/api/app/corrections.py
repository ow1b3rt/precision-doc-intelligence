from collections import defaultdict
from io import BytesIO
import re
import unicodedata

from docx import Document

from date_rules import calendar_day, with_ad_dates
from .db import Document as SourceDocument, Job, ProfileFact, Translation
from .profiles import comparison_value, normalize, profile_query
from .storage import path_for, validate_word
from .word_text import body_paragraphs, text_runs, word_text, yellow_highlight


LABELS = {
    "full_name": "full name|name|name and surname|पूरा नाम|नाम थर",
    "date_of_birth": "date of birth|birth date|जन्म मिति",
    "citizenship_number": "citizenship number|citizenship no|नागरिकता नम्बर|नागरिकता नं",
    "national_id_number": "national id number|national id no|national identification number|राष्ट्रिय परिचयपत्र नम्बर",
}
KEYS = {alias: key for key, aliases in LABELS.items() for alias in aliases.split("|")}
NUMBER = re.compile(r"[0-9]+(?:[./-][0-9]+)*")


def field_value(key, value):
    value = " ".join(value.split())
    if not 0 < len(value) <= 160:
        return None
    if key == "date_of_birth":
        return with_ad_dates(value) if calendar_day(value) is not None else None
    if key != "full_name":
        return value if NUMBER.fullmatch(normalize(value)) else None
    letters = [unicodedata.category(char)[0] for char in value if char not in " -.'’"]
    return value if "L" in letters and all(kind in {"L", "M"} for kind in letters) else None


def printed_fields(data):
    """Read explicitly labeled body fields and keep ambiguous occurrences detectable."""
    validate_word(data)
    body = Document(BytesIO(data)).element.body
    fields = defaultdict(list)

    def record(label, value, *nodes):
        key = KEYS.get(normalize(label).rstrip(".:ः# "))
        if key is not None:
            uncertain = any(yellow_highlight(run) for node in nodes for run in text_runs(node))
            fields[key].append(None if uncertain else field_value(key, value))

    for paragraph in body_paragraphs(body):
        pieces = re.split(r"[:ः]", word_text(paragraph), maxsplit=1)
        if len(pieces) == 2 and pieces[1].strip():
            record(*pieces, paragraph)
    for row in body.xpath(".//w:tr"):
        cells = row.xpath("./w:tc")
        for label, value in zip(cells, cells[1:]):
            if len(label.xpath("./w:p")) == 1 and len(value.xpath("./w:p")) == 1:
                record(word_text(label), word_text(value), label, value)
    return fields


def correction_matches(db, person, document, corrected):
    result = {"base_version": None, "changes": []}
    base = db.get(Translation, corrected.correction_base_id) if corrected.correction_base_id else None
    if (base is None or base.document_id != document.id or base.source_revision != corrected.source_revision
            or base.source_pages != corrected.source_pages):
        return result, {}
    result["base_version"] = base.version
    if (person.archived_at or document.archived_at or document.grouping_status != "CONFIRMED"
            or document.revision != corrected.source_revision):
        return result, {}

    before = printed_fields(path_for(base.docx_storage_key).read_bytes())
    after = printed_fields(path_for(corrected.docx_storage_key).read_bytes())
    evidence = defaultdict(list)
    for fact, job, _ in db.execute(profile_query(person.id).where(
        SourceDocument.id == document.id, Job.status == "SUCCEEDED", ProfileFact.field_key.in_(tuple(LABELS)),
    )):
        if job.payload["revision"] == corrected.source_revision and job.payload["pages"] == corrected.source_pages:
            evidence[fact.field_key].append(fact)

    matches = {}
    for key, old_values in before.items():
        new_values = after.get(key, [])
        if len(old_values) != 1 or len(new_values) != 1 or not old_values[0] or not new_values[0]:
            continue
        old, new = old_values[0], new_values[0]
        previous, replacement = comparison_value(key, old), comparison_value(key, new)
        if previous == replacement:
            continue
        candidates = []
        for fact in evidence[key]:
            current = comparison_value(key, fact.value)
            saved = fact.review_status == "CONFIRMED" and fact.confirmed_from_translation_id == corrected.id
            if fact.review_status != "DISMISSED" and (current == previous or (saved and current == replacement)):
                candidates.append((fact, saved))
        if len(candidates) != 1:
            continue
        fact, saved = candidates[0]
        upload, page = corrected.source_pages[fact.source_page_order - 1]
        matches[fact.id] = (fact, new, saved)
        result["changes"].append({"fact_id": fact.id, "label": fact.label, "before": with_ad_dates(old),
                                  "after": with_ad_dates(new), "upload_id": upload, "page": page,
                                  "confirmed": saved})
    return result, matches
