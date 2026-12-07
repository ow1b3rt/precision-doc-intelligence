from io import BytesIO
from itertools import groupby

from docx import Document
from docx.oxml.ns import qn

from date_rules import set_text
from .word_text import MC, PARAGRAPH, TEXT_BOX, body_paragraphs, text_runs, word_text, yellow_highlight


def highlighted_runs(paragraph):
    allowed = {qn("w:rPr"), qn("w:t")}

    def editable(run):
        return yellow_highlight(run) and bool(run.xpath("./w:t")) and all(child.tag in allowed for child in run)

    groups = []
    for is_editable, runs in groupby(text_runs(paragraph), key=editable):
        if is_editable:
            nodes = [node for run in runs for node in run.xpath("./w:t")]
            if any(node.text for node in nodes):
                groups.append(nodes)
    return groups


def alternate_paragraph(paragraph):
    choice = next(paragraph.iterancestors(MC + "Choice"), None)
    if choice is None or next(paragraph.iterancestors(TEXT_BOX), None) is None:
        return None
    fallback = choice.getparent().find(MC + "Fallback")
    if fallback is None:
        return None
    originals = [item for item in choice.iter(PARAGRAPH) if next(item.iterancestors(TEXT_BOX), None) is not None]
    copies = [item for item in fallback.iter(PARAGRAPH) if next(item.iterancestors(TEXT_BOX), None) is not None]
    if len(originals) != len(copies):
        return None
    alternate = copies[originals.index(paragraph)]
    return alternate if word_text(alternate) == word_text(paragraph) else None


def node_text(nodes):
    return "".join(node.text or "" for node in nodes)


def reviewable(document):
    for part in document.part.package.parts:
        name = str(part.partname)
        if name != "/word/document.xml" and not name.startswith(("/word/header", "/word/footer")):
            continue
        root = document.element.body if name == "/word/document.xml" else part.element
        for paragraph in body_paragraphs(root):
            groups = highlighted_runs(paragraph)
            if not groups:
                continue
            alternate = alternate_paragraph(paragraph)
            copies = highlighted_runs(alternate) if alternate is not None else []
            choice = next(paragraph.iterancestors(MC + "Choice"), None)
            if choice is not None and next(paragraph.iterancestors(TEXT_BOX), None) is not None:
                fallback = choice.getparent().find(MC + "Fallback")
                if (fallback is not None and next(fallback.iter(TEXT_BOX), None) is not None
                        and list(map(node_text, groups)) != list(map(node_text, copies))):
                    continue
            for index, nodes in enumerate(groups):
                yield paragraph, nodes, copies[index] if copies else []


def highlight_list(data):
    return [{"id": index, "text": node_text(nodes), "context": word_text(paragraph)[:300]}
            for index, (paragraph, nodes, _) in enumerate(reviewable(Document(BytesIO(data))))]


def apply_highlights(data, edits):
    document = Document(BytesIO(data))
    groups = list(reviewable(document))
    seen = set()
    for edit in edits:
        if edit.id in seen or edit.id >= len(groups):
            raise ValueError("Invalid highlight selection")
        seen.add(edit.id)
        _, nodes, alternate = groups[edit.id]
        for group in (nodes, alternate):
            offset = 0
            for index, node in enumerate(group):
                end = offset + len(node.text or "")
                set_text(node, edit.text[offset:end] if index + 1 < len(group) else edit.text[offset:])
                offset = end
                if edit.confirmed:
                    run = node.getparent()
                    for mark in run.xpath("./w:rPr/w:highlight"):
                        mark.getparent().remove(mark)
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()
