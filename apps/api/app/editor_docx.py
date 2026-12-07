import re
from copy import copy
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from lxml import etree

from .storage import MAX_BYTES


VML = "{urn:schemas-microsoft-com:vml}"
STORY_XML = re.compile(r"word/(?:document|header[^/]*|footer[^/]*|footnotes|endnotes)\.xml")


def style_properties(style):
    properties = {}
    for rule in style.split(";"):
        key, delimiter, value = rule.partition(":")
        if delimiter:
            properties[key.strip().lower()] = value.strip().lower()
    return properties


def editor_story(xml, parser):
    root = etree.fromstring(xml, parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("Unsupported Word XML")
    changed = False
    for box in root.iter(VML + "textbox"):
        shape = box.getparent()
        if shape is None or not shape.tag.startswith(VML):
            continue
        style = box.get("style", "")
        anchor = style_properties(style).get("v-text-anchor")
        if not anchor or anchor != style_properties(shape.get("style", "")).get("v-text-anchor"):
            continue
        # The browser editor reads this property on the shape. A duplicate on the
        # textbox itself can cause it to drop the entire drawing and its text.
        remaining = [rule for rule in style.split(";")
                     if rule.partition(":")[0].strip().lower() != "v-text-anchor" and rule.strip()]
        if remaining:
            box.set("style", ";".join(remaining))
        else:
            del box.attrib["style"]
        changed = True
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True) if changed else None


def editor_docx(path):
    """Prepare a compatible copy for Full edit, or return None when no changes are needed."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        with ZipFile(path) as source:
            members = source.infolist()
            if (len(members) > 2000 or len(set(source.namelist())) != len(members)
                    or sum(member.file_size for member in members) > MAX_BYTES * 3):
                raise ValueError("Word archive exceeds resource limits")
            updated = {}
            for member in members:
                if STORY_XML.fullmatch(member.filename):
                    story = editor_story(source.read(member), parser)
                    if story is not None:
                        updated[member.filename] = story
            if not updated:
                return None
            buffer = BytesIO()
            with ZipFile(buffer, "w") as target:
                for member in members:
                    content = updated.get(member.filename)
                    target.writestr(copy(member), source.read(member) if content is None else content)
            return buffer.getvalue()
    except (BadZipFile, etree.XMLSyntaxError, RuntimeError, NotImplementedError) as exc:
        raise ValueError("Invalid Word archive") from exc
