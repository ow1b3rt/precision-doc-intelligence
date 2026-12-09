import hashlib
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION_START
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Twips
from docx.table import Table
from sqlalchemy import func, select

from .db import LayoutTemplate, User
from .formats import AMBIGUITY_TOLERANCE, MATCH_TOLERANCE, format_distance, source_signature
from .storage import path_for, source_pdf, validate_word


PAGE_DIMENSIONS = ("page_width", "page_height", "top_margin", "bottom_margin", "left_margin",
                   "right_margin", "header_distance", "footer_distance", "gutter")
PARAGRAPH_STYLES = {"Normal", "Title", "Subtitle", "Caption", *(f"Heading {level}" for level in range(1, 10))}
TABLE_STYLES = {"Normal Table", "Table Grid"}


def enum_value(value):
    return int(value) if value is not None else None


def length_value(value):
    return value.twips if value is not None else None


def layout_of(doc):
    if len(doc.element.body.xpath(".//w:tbl")) != len(doc.tables):
        raise ValueError("Nested tables are not supported in reusable layouts")
    blocks = list(doc.iter_inner_content())
    if len(blocks) > 200 or sum(len(table._tbl.xpath(".//w:tc")) for table in doc.tables) > 400:
        raise ValueError("Document layout exceeds the template size limit")
    sections = [{"page": {name: length_value(getattr(section, name)) for name in PAGE_DIMENSIONS},
                 "orientation": int(section.orientation), "start": int(section.start_type)} for section in doc.sections]
    result = []
    for block in blocks:
        if isinstance(block, Table):
            result.append({"kind": "table", "columns": [length_value(col.width) for col in block.columns],
                           "alignment": enum_value(block.alignment), "autofit": block.autofit,
                           "style": block.style.name if block.style.name in TABLE_STYLES else None,
                           "rows": [[row.grid_cols_before, row.grid_cols_after,
                                     [[cell.grid_span, cell.vMerge] for cell in row._tr.tc_lst]] for row in block.rows]})
        else:
            result.append({"kind": "paragraph", "section_break": bool(block._p.xpath("./w:pPr/w:sectPr")),
                           "alignment": enum_value(block.alignment),
                           "style": block.style.name if block.style.name in PARAGRAPH_STYLES else None})
    return {"sections": sections, "blocks": result}


def template_from(data):
    validate_word(data)
    layout = layout_of(Document(BytesIO(data)))
    return layout, hashlib.sha256(json.dumps(layout, sort_keys=True).encode("utf-8")).hexdigest()


def layout_family(document_type):
    family = " ".join(document_type.lower().split())[:80]
    if family in {"lal purja", "lalpurja", "land title"}:
        return "land"
    return family if family not in {"", "unknown"} else None


def find_format(db, owner_id, family, signature):
    if not family or signature is None:
        return None, False
    matches = []
    query = select(LayoutTemplate).where(LayoutTemplate.owner_id == owner_id, LayoutTemplate.document_type == family,
                                         LayoutTemplate.source_signature.is_not(None))
    for template in db.scalars(query.execution_options(populate_existing=True)):
        if template.source_signature is None:
            continue
        distance = format_distance(signature, template.source_signature)
        if distance is not None and distance <= AMBIGUITY_TOLERANCE:
            matches.append((template, distance))
    if len(matches) == 1 and matches[0][1] <= MATCH_TOLERANCE:
        return matches[0][0], False
    return None, bool(matches)


def ruled_layout(data):
    try:
        layout, digest = template_from(data)
    except ValueError:
        return None
    return (layout, digest) if any(block["kind"] == "table" for block in layout["blocks"]) else None


def remember_layout(db, owner_id, family, signature, data, *, approved=False):
    """Register a novel form at most once per owner, including concurrent translations."""
    if not family or signature is None:
        return None
    blueprint = ruled_layout(data)
    if blueprint is None:
        return None
    db.scalar(select(User.id).where(User.id == owner_id).with_for_update())
    matched, uncertain = find_format(db, owner_id, family, signature)
    if matched is not None or uncertain:
        return matched
    layout, digest = blueprint
    scope = (LayoutTemplate.owner_id == owner_id, LayoutTemplate.document_type == family)
    if approved:
        legacy = db.scalars(select(LayoutTemplate).where(*scope, LayoutTemplate.approval_status == "APPROVED",
            LayoutTemplate.source_signature.is_(None), LayoutTemplate.layout_hash == digest)).all()
        if len(legacy) == 1:
            legacy[0].source_signature = signature
            return legacy[0]
    version = (db.scalar(select(func.max(LayoutTemplate.version)).where(*scope)) or 0) + 1
    template = LayoutTemplate(owner_id=owner_id, document_type=family, name=f"Layout {version}", version=version,
                              layout=layout, layout_hash=digest, source_signature=signature, approval_status="CANDIDATE")
    db.add(template)
    db.flush()
    return template


def learn_approved_translation(db, person, document, translation):
    family = layout_family(document.document_type)
    if (not family or document.grouping_status != "CONFIRMED" or document.archived_at or document.deleted_at
            or person.archived_at or person.deleted_at or translation.source_revision != document.revision
            or translation.layout_template_id is not None):
        return
    try:
        data = path_for(translation.docx_storage_key).read_bytes()
        if translation.layout_candidate_id is None:
            if not 1 <= len(translation.source_pages) <= 8:
                return
            with TemporaryDirectory() as folder:
                source = Path(folder) / "source.pdf"
                source_pdf(db, translation.source_pages, source)
                template = remember_layout(db, person.layout_owner_id, family, source_signature(source), data, approved=True)
            if template is None:
                return
            translation.layout_candidate_id = template.id
        else:
            db.scalar(select(User.id).where(User.id == person.layout_owner_id).with_for_update())
            template = db.get(LayoutTemplate, translation.layout_candidate_id, populate_existing=True)
    except (OSError, ValueError, RuntimeError):
        return
    if (template is not None and template.owner_id == person.layout_owner_id
            and template.document_type == family and template.approval_status == "CANDIDATE"):
        blueprint = ruled_layout(data)
        if blueprint is not None:
            template.layout, template.layout_hash = blueprint
            template.approval_status = "APPROVED"


def layout_instructions(layout):
    return ("\n\nUse this reusable editable Word layout. Page dimensions and column widths are in twips. "
            "Follow its body block order where the source supports it. Reuse table rows and merged cells "
            "only for literal source tables. Use editable text boxes for positioned regions, even when "
            "a saved layout uses table cells to position them. "
            "Do not omit, invent, duplicate, or relocate source content to force a fit. "
            "Expand rows as needed and preserve editable text and yellow uncertainty highlighting.\n" +
            json.dumps(layout, separators=(",", ":")))


def topology(layout):
    return [(block["kind"], len(block["columns"]), block["rows"]) if block["kind"] == "table"
            else (block["kind"], block["section_break"]) for block in layout["blocks"]]


def standardize(data, template):
    """Apply saved style and geometry only when the new document has the same shape."""
    if template is None:
        return data, None
    doc = Document(BytesIO(data))
    try:
        current = layout_of(doc)
    except ValueError:
        return data, "NEEDS_REVIEW"
    if len(doc.sections) != len(template["sections"]) or topology(current) != topology(template):
        return data, "NEEDS_REVIEW"
    for section, saved in zip(doc.sections, template["sections"]):
        section.orientation = WD_ORIENT(saved["orientation"])
        section.start_type = WD_SECTION_START(saved["start"])
        for name, value in saved["page"].items():
            setattr(section, name, Twips(value) if value is not None else None)
    for block, saved in zip(doc.iter_inner_content(), template["blocks"]):
        if saved["style"] is not None and saved["style"] in doc.styles:
            block.style = saved["style"]
        alignment = saved["alignment"]
        if isinstance(block, Table):
            block.autofit = saved["autofit"]
            block.alignment = WD_TABLE_ALIGNMENT(alignment) if alignment is not None else None
            for col, width in zip(block.columns, saved["columns"]):
                if width is not None:
                    col.width = Twips(width)
            for row in block.rows:
                column = row.grid_cols_before
                for cell in row._tr.tc_lst:
                    widths = saved["columns"][column:column + cell.grid_span]
                    if widths and all(width is not None for width in widths):
                        cell.width = Twips(sum(widths))
                    column += cell.grid_span
        else:
            block.alignment = WD_ALIGN_PARAGRAPH(alignment) if alignment is not None else None
    buffer = BytesIO()
    doc.save(buffer)
    result = buffer.getvalue()
    validate_word(result)
    return result, "APPLIED"
