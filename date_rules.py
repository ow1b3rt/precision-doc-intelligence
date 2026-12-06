from bisect import bisect_left, bisect_right
from copy import deepcopy
from datetime import date
from io import BytesIO
from pathlib import Path
import re
from unicodedata import decimal

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import nepali_datetime


RULE_PATH = Path(__file__).resolve().parent / "prompts/calendar.md"
SPACE = r"[^\S\r\n]"
SEPARATOR = rf"{SPACE}*[-/.–]{SPACE}*"
DATE_TEXT = rf"(?:\d{{4}}{SEPARATOR}\d{{1,2}}{SEPARATOR}\d{{1,2}}|\d{{1,2}}{SEPARATOR}\d{{1,2}}{SEPARATOR}\d{{4}})"
DATE_FRAGMENT = rf"(?:[\d?—]{{4}}(?:{SEPARATOR}[\d?—]{{1,2}}){{0,2}}|[\d?—]{{1,2}}{SEPARATOR}[\d?—]{{1,2}}{SEPARATOR}[\d?—]{{4}}|—)"
BS_READING = rf"(?:{DATE_TEXT}|{DATE_FRAGMENT})"
BS_MARK = r"(?:b[ \t]*\.?[ \t]*s\.?|वि[ \t]*\.?[ \t]*सं\.?|विक्रम[ \t]+संवत्?)"
AD_MARK = r"a[ \t]*\.?[ \t]*d\.?"
PAIR = re.compile(
    rf"(?<![\w/.-])(?P<original>(?:(?P<suffix>{BS_READING}){SPACE}*{BS_MARK}|"
    rf"{BS_MARK}{SPACE}*(?P<prefix>{BS_READING})))(?!\w)"
    rf"(?P<companion>{SPACE}*\({SPACE}*{DATE_TEXT}{SPACE}*{AD_MARK}{SPACE}*\))?", re.IGNORECASE,
)
AD_DATE = re.compile(rf"(?P<value>{DATE_TEXT}){SPACE}+{AD_MARK}", re.IGNORECASE)
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def calendar_instructions():
    return RULE_PATH.read_text(encoding="utf-8").strip()


def date_parts(value):
    first, middle, last = re.split(SEPARATOR, value)
    ordered = (first, middle, last) if len(first) == 4 else (last, middle, first)
    return tuple(int("".join(str(decimal(char)) for char in item)) for item in ordered)


def gregorian(bs_match):
    try:
        return nepali_datetime.date(*date_parts(bs_match["suffix"] or bs_match["prefix"])).to_datetime_date()
    except (ValueError, OverflowError):
        return None


def calendar_day(text):
    """Compare complete explicitly dated profile values across calendars."""
    value = text.strip()
    bs = PAIR.fullmatch(value)
    if bs:
        return gregorian(bs)
    ad = AD_DATE.fullmatch(value)
    if ad:
        try:
            return date(*date_parts(ad["value"]))
        except ValueError:
            return None
    return None


def original_date(text):
    match = PAIR.fullmatch(text)
    return (match["suffix"] or match["prefix"]) if match is not None else text


def date_edits(text, uncertain=()):
    for match in PAIR.finditer(text):
        start, end = match.span("original")
        highlighted = any(left < end and right > start for left, right in uncertain)
        equivalent = None if highlighted else gregorian(match)
        yield start, match.end(), f"{equivalent.isoformat()} A.D." if equivalent else None


def with_ad_dates(value):
    for start, end, replacement in reversed(list(date_edits(value))):
        value = value[:start] + (replacement or "—") + value[end:]
    return value


def set_text(node, value):
    node.text = value
    if value and (value[0].isspace() or value[-1].isspace()):
        node.set(XML_SPACE, "preserve")


def insert_highlighted_dash(node, offset):
    run = node.getparent()
    tail, mark = OxmlElement("w:r"), OxmlElement("w:r")
    if run.rPr is not None:
        tail.append(deepcopy(run.rPr))
        mark.append(deepcopy(run.rPr))
    value = node.text or ""
    set_text(node, value[:offset])
    tail_text = OxmlElement("w:t")
    set_text(tail_text, value[offset:])
    tail.append(tail_text)
    for child in list(run)[run.index(node) + 1:]:
        tail.append(child)
    mark.get_or_add_rPr().get_or_add_highlight().set(qn("w:val"), "yellow")
    mark.add_t("—")
    run.addnext(tail)
    run.addnext(mark)


def apply_ad_dates(data):
    """Update editable dates in Word without replacing their original runs."""
    document = Document(BytesIO(data))
    changed = False
    paragraph_tag, run_tag = qn("w:p"), qn("w:r")
    for part in document.part.package.parts:
        name = str(part.partname)
        if name != "/word/document.xml" and not name.startswith(("/word/header", "/word/footer")):
            continue
        for paragraph in part.element.iter(paragraph_tag):
            nodes, ends, texts, uncertain = [], [], [], []
            offset = 0
            for node in paragraph.iter(qn("w:t")):
                if not node.text or next(node.iterancestors(paragraph_tag), None) != paragraph:
                    continue
                end = offset + len(node.text)
                run = next(node.iterancestors(run_tag), None)
                if run is not None and run.xpath('./w:rPr/w:highlight[@w:val="yellow"]'):
                    uncertain.append((offset, end))
                nodes.append(node)
                ends.append(end)
                texts.append(node.text)
                offset = end
            for start, end, replacement in reversed(list(date_edits("".join(texts), uncertain))):
                first, last = bisect_right(ends, start), bisect_left(ends, end)
                left = start - (ends[first - 1] if first else 0)
                right = end - (ends[last - 1] if last else 0)
                prefix = (nodes[first].text or "")[:left]
                suffix = (nodes[last].text or "")[right:]
                for index in range(first, last + 1):
                    value = (prefix + (replacement or "") if index == first else "") + (suffix if index == last else "")
                    set_text(nodes[index], value)
                if replacement is None:
                    insert_highlighted_dash(nodes[first], left)
                changed = True
    if not changed:
        return data
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()
