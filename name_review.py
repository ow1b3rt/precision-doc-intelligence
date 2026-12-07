from copy import deepcopy
from io import BytesIO
import re
from unicodedata import category

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from date_rules import set_text


PERSON = r"(?:applicant|holder|bearer|owner|father|mother|spouse|husband|wife|child|witness)"
NAME_LABEL = re.compile(
    rf"(?:name(?: and surname| of (?:the )?{PERSON})?|full name|"
    rf"{PERSON}(?:['’]s)? (?:full )?name)", re.IGNORECASE,
)
P = qn("w:p")
R = qn("w:r")
T = qn("w:t")
RPR = qn("w:rPr")


def name_value(text):
    value = text.strip()
    return value and any(category(char).startswith("L") for char in value) and all(
        char in " .'-’‐‑" or category(char)[0] in {"L", "M"} for char in value
    )


def mark_range(paragraph, start):
    offset = 0
    changed = False
    for run in [item for item in paragraph.iter(R) if next(item.iterancestors(P), None) == paragraph]:
        nodes = [item for item in run if item.tag == T]
        text = "".join(node.text or "" for node in nodes)
        end = offset + len(text)
        if text.strip() and end > start and all(item.tag in {RPR, T} for item in run):
            suffix = text[max(start - offset, 0):]
            if suffix.strip() and not run.xpath('./w:rPr/w:highlight[@w:val="yellow"]'):
                target = run
                if offset < start:
                    target = OxmlElement("w:r")
                    if run.rPr is not None:
                        target.append(deepcopy(run.rPr))
                    target.add_t(suffix)
                    run.addnext(target)
                    set_text(nodes[0], text[:start - offset])
                    for node in nodes[1:]:
                        run.remove(node)
                target.get_or_add_rPr().get_or_add_highlight().set(qn("w:val"), "yellow")
                changed = True
        offset = end
    return changed


def paragraph_text(paragraph):
    return "".join(item.text or "" for item in paragraph.iter(T) if next(item.iterancestors(P), None) == paragraph)


def require_name_review(data):
    """Flag explicitly labeled personal-name fields even if the model omitted highlighting."""
    doc = Document(BytesIO(data))
    changed = False
    for part in doc.part.package.parts:
        name = str(part.partname)
        if name != "/word/document.xml" and not name.startswith(("/word/header", "/word/footer")):
            continue
        for paragraph in part.element.iter(P):
            text = paragraph_text(paragraph)
            match = re.fullmatch(r"\s*(.+?)\s*[:：]\s*(.+)", text)
            if match and NAME_LABEL.fullmatch(match[1]) and name_value(match[2]):
                changed |= mark_range(paragraph, match.start(2))
        for row in part.element.xpath(".//w:tr"):
            cells = row.xpath("./w:tc")
            for label, value in zip(cells, cells[1:]):
                labels, values = label.xpath("./w:p"), value.xpath("./w:p")
                if len(labels) != 1 or len(values) != 1:
                    continue
                label_text = paragraph_text(labels[0]).strip().rstrip(":：").strip()
                if NAME_LABEL.fullmatch(label_text) and name_value(paragraph_text(values[0])):
                    changed |= mark_range(values[0], 0)
    if not changed:
        return data
    result = BytesIO()
    doc.save(result)
    return result.getvalue()
