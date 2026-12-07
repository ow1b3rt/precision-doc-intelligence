from docx.oxml.ns import qn


PARAGRAPH = qn("w:p")
TEXT_BOX = qn("w:txbxContent")
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"


def body_paragraphs(body):
    """Read text box stories once when Word supplies a compatibility copy."""
    for paragraph in body.iter(PARAGRAPH):
        if next(paragraph.iterancestors(TEXT_BOX), None) is not None:
            fallback = next(paragraph.iterancestors(MC + "Fallback"), None)
            if fallback is not None and any(
                next(choice.iter(TEXT_BOX), None) is not None
                for choice in fallback.getparent()
                if choice.tag == MC + "Choice"
            ):
                continue
        yield paragraph


def text_runs(node):
    if node.tag == PARAGRAPH:
        return [run for run in node.xpath(".//w:r")
                if next(run.iterancestors(PARAGRAPH), None) == node]
    story = next(node.iterancestors(TEXT_BOX), None)
    return [run for run in node.xpath(".//w:r")
            if next(run.iterancestors(TEXT_BOX), None) == story]


def word_text(node):
    return "".join(item.text or "" for run in text_runs(node) for item in run.xpath("./w:t"))


def yellow_highlight(run):
    return bool(run.xpath('./w:rPr/w:highlight[@w:val="yellow"]'))
