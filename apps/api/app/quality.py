import base64
from collections import Counter, defaultdict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
import unicodedata

from docx import Document
import pymupdf

from date_rules import original_date
from .storage import pdf_lock, validate_word
from .word_text import body_paragraphs, text_runs, word_text, yellow_highlight


PROMPT = Path(__file__).resolve().parents[3] / "prompts/verify_regions.md"
LABELS = {
    "citizenship number": ("citizenship number", "citizenship no", "नागरिकता नम्बर", "नागरिकता नं"),
    "registration number": ("registration number", "registration no", "दर्ता नम्बर", "दर्ता नं"),
    "certificate number": ("certificate number", "certificate no", "प्रमाणपत्र नम्बर", "प्रमाणपत्र नं"),
    "date of birth": ("date of birth", "birth date", "जन्म मिति"),
    "issue date": ("date of issue", "issue date", "जारी मिति"),
    "registration date": ("registration date", "date of registration", "दर्ता मिति"),
    "total amount": ("total amount", "कुल रकम", "जम्मा रकम"),
}
TYPES = {alias: label for label, aliases in LABELS.items() for alias in aliases}
ALTERNATIVES = "|".join(map(re.escape, sorted(TYPES, key=len, reverse=True)))
LABEL = re.compile(rf"^({ALTERNATIVES})\.?\s*[:ः#]?\s*$")
FIELD = re.compile(rf"^({ALTERNATIVES})\.?(?:\s*[:ः#]\s*|\s+)(.+)$")
NUMBER = re.compile(r"[0-9]+(?:[-./][0-9]+)*")
DATE = re.compile(r"[0-9]+[-./–][0-9]+[-./–][0-9]+(?:\s*a\.?\s*d\.?)?")
AMOUNT = re.compile(r"(?:npr\s*|rs\.?\s*|रु\.?\s*)?([0-9]+(?:,[0-9]{2,3})*(?:\.[0-9]{1,2})?)")


@dataclass(frozen=True)
class RegionReview:
    instructions: str
    regions: list[dict]


def normalized(text):
    text = unicodedata.normalize("NFC", text).casefold()
    text = "".join(str(unicodedata.decimal(char)) if char.isdecimal() else char
                   for char in text if unicodedata.category(char) != "Cf")
    return " ".join(text.split())


def field(text):
    match = FIELD.fullmatch(normalized(text))
    if not match:
        return None
    label, value = match.groups()
    kind = TYPES[label]
    if "date" in kind:
        original = original_date(value)
        if DATE.fullmatch(original):
            return kind, re.split(r"\s+a", original, maxsplit=1)[0]
    elif kind == "total amount":
        amount = AMOUNT.fullmatch(value)
        if amount:
            return kind, amount[1].replace(",", "")
    elif NUMBER.fullmatch(value):
        return kind, value
    return None


def observed_fields(data):
    document = Document(BytesIO(data))
    body = document.element.body

    def checked(node):
        return not any(yellow_highlight(run) for run in text_runs(node))

    counts = Counter()
    for paragraph in body_paragraphs(body):
        value = field(word_text(paragraph))
        if value and checked(paragraph):
            counts[value] += 1
    for row in body.xpath(".//w:tr"):
        cells = row.xpath("./w:tc")
        for label, value in zip(cells, cells[1:]):
            label_text = word_text(label)
            if LABEL.fullmatch(normalized(label_text)) and checked(label) and checked(value):
                combined = field(f"{label_text} {word_text(value)}")
                if combined:
                    counts[combined] += 1
    return counts


def verification_regions(source, data):
    """Return targeted input for supported printed fields, or fall back to full verification."""
    validate_word(data)
    observed = observed_fields(data)
    expected = Counter()
    evidence = []
    with pdf_lock, pymupdf.open(source, filetype="pdf") as pdf:
        for page in pdf:
            page_area = page.rect.get_area()
            image_area = sum((pymupdf.Rect(image["bbox"]) & page.rect).get_area()
                             for image in page.get_image_info())
            if page.rotation or image_area > page_area * 0.1:
                return None
            found = []
            for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
                for line in block.get("lines", []):
                    value = field("".join(span["text"] for span in line["spans"]))
                    if value is not None:
                        expected[value] += 1
                        found.append((page.number, pymupdf.Rect(line["bbox"]), value))
            if not found:
                return None
            evidence.extend(found)

        expected_kinds = Counter()
        observed_kinds = Counter()
        for (kind, _), count in expected.items():
            expected_kinds[kind] += count
        if any(count > 1 for count in expected_kinds.values()):
            return None
        for (kind, _), count in observed.items():
            observed_kinds[kind] += count
        # An unexpected field type has no source region we can send for independent review.
        if observed_kinds.keys() - expected_kinds.keys():
            return None
        unresolved = defaultdict(list)
        for number, bbox, value in evidence:
            kind, _ = value
            if observed[value] != expected[value] or observed_kinds[kind] > expected_kinds[kind]:
                unresolved[number].append((bbox, kind))
        if len(unresolved) > 8:
            return None

        regions = []
        for number, fields in unresolved.items():
            page = pdf[number]
            clip = pymupdf.Rect(fields[0][0])
            for bbox, _ in fields[1:]:
                clip |= bbox
            clip = pymupdf.Rect(clip.x0 - 12, clip.y0 - 8, clip.x1 + 12, clip.y1 + 8) & page.rect
            if clip.is_empty or clip.get_area() > page.rect.get_area() * 0.65:
                return None
            zoom = min(2.5, 1600 / max(clip.width, clip.height))
            jpeg = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip).tobytes("jpeg")
            kinds = ", ".join(sorted({kind for _, kind in fields}))
            regions.extend([
                {"type": "input_text", "text": f"Source page {number + 1}. Review these field types: {kinds}."},
                {"type": "input_image", "detail": "high",
                 "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")},
            ])
    return RegionReview(PROMPT.read_text(encoding="utf-8") if regions else "", regions)
