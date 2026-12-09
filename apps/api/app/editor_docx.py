import re
from copy import copy
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from lxml import etree

from .storage import MAX_BYTES


VML = "{urn:schemas-microsoft-com:vml}"
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
STORY_XML = re.compile(r"word/(?:document|header[^/]*|footer[^/]*|footnotes|endnotes)\.xml")
POSITION_LENGTH = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:pt|in|cm|mm|pc|px)|0")


def style_properties(style):
    properties = {}
    for rule in style.split(";"):
        key, delimiter, value = rule.partition(":")
        if delimiter:
            properties[key.strip().lower()] = value.strip().lower()
    return properties


def normalize_positions(root):
    changed = False
    for picture in root.iter(WORD + "pict"):
        for shape in picture:
            if not isinstance(shape.tag, str) or not shape.tag.startswith(VML):
                continue
            style = shape.get("style", "")
            properties = style_properties(style)
            if properties.get("position") != "absolute":
                continue
            replacements = {}
            for edge, axis in (("left", "horizontal"), ("top", "vertical")):
                margin = f"margin-{edge}"
                if (margin not in properties and properties.get(f"mso-position-{axis}-relative")
                        and properties.get(f"mso-position-{axis}", "absolute") == "absolute"
                        and POSITION_LENGTH.fullmatch(properties.get(edge, ""))):
                    replacements[edge] = margin
            if replacements:
                # Word uses margin offsets for floating shapes anchored to a Word reference.
                rules = []
                for rule in style.split(";"):
                    name, separator, value = rule.partition(":")
                    replacement = replacements.get(name.strip().lower())
                    rules.append(f"{replacement}:{value}" if separator and replacement else rule)
                shape.set("style", ";".join(rules))
                changed = True
    return changed


def normalize_editor_anchors(root):
    changed = False
    for box in root.iter(VML + "textbox"):
        shape = box.getparent()
        if shape is None or not shape.tag.startswith(VML):
            continue
        style = box.get("style", "")
        anchor = style_properties(style).get("v-text-anchor")
        shape_style = shape.get("style", "")
        shape_anchor = style_properties(shape_style).get("v-text-anchor")
        if not anchor or (shape_anchor and shape_anchor != anchor):
            continue
        # The browser editor drops drawings with an anchor on the textbox.
        # Keep the anchor on the shape so both placement and text survive.
        if not shape_anchor:
            shape.set("style", ";".join(filter(None, (shape_style.rstrip().rstrip(";"),
                                                      f"v-text-anchor:{anchor}"))))
        remaining = [rule for rule in style.split(";")
                     if rule.partition(":")[0].strip().lower() != "v-text-anchor" and rule.strip()]
        if remaining:
            box.set("style", ";".join(remaining))
        else:
            del box.attrib["style"]
        changed = True
    return changed


def compatible_story(xml, parser, for_edit):
    root = etree.fromstring(xml, parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("Unsupported Word XML")
    changed = normalize_positions(root)
    if for_edit:
        changed = normalize_editor_anchors(root) or changed
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True) if changed else None


def compatible_docx(path, *, for_edit=False):
    """Return a Word-compatible copy when the saved document needs normalization."""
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
                    story = compatible_story(source.read(member), parser, for_edit)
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
