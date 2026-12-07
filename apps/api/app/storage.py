import hashlib
import os
import warnings
from itertools import groupby
from pathlib import Path
from threading import RLock
from uuid import UUID, uuid4

import pymupdf
from PIL import Image, ImageOps

ROOT = Path(os.getenv("DOCUMENT_STORAGE", "storage")).resolve()
MAX_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", "25000000"))
MAX_PAGES = int(os.getenv("MAX_UPLOAD_PAGES", "100"))
MAX_PIXELS = 24_000_000
IMAGE_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "TIFF": "image/tiff"}
AREAS = {"originals", "translations", "previews", "exports", "temporary"}
pdf_lock = RLock()


def same_word_contents(left, right):
    from io import BytesIO
    from zipfile import ZipFile

    with ZipFile(BytesIO(left)) as before, ZipFile(BytesIO(right)) as after:
        names = set(before.namelist())
        return names == set(after.namelist()) and all(before.read(name) == after.read(name) for name in names)


def validate_word(data):
    from io import BytesIO
    from zipfile import BadZipFile, ZipFile

    from lxml import etree
    from main import validate_docx

    if len(data) > MAX_BYTES:
        raise ValueError("Word file exceeds the size limit")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if (len(members) > 2000 or len(set(archive.namelist())) != len(members)
                    or sum(item.file_size for item in members) > MAX_BYTES * 3):
                raise ValueError("Word archive exceeds resource limits")
            for item in members:
                name = item.filename.lower()
                if ("vba" in name or name.startswith(("word/embeddings/", "word/activex/"))
                        or item.flag_bits & 1):
                    raise ValueError("Active content is not supported")
                if name.endswith((".rels", ".xml")):
                    root = etree.fromstring(archive.read(item), parser)
                    if root.getroottree().docinfo.doctype:
                        raise ValueError("XML document types are not supported")
                    for node in root.iter():
                        if node.get("TargetMode", "").lower() == "external":
                            if not node.get("Type", "").endswith("/hyperlink"):
                                raise ValueError("External document relationships are not supported")
                        if isinstance(node.tag, str) and node.tag.rsplit("}", 1)[-1] in {
                            "instrText", "fldSimple", "altChunk", "object"
                        }:
                            raise ValueError("Active Word fields are not supported")
        validate_docx(data)
    except (BadZipFile, etree.XMLSyntaxError, RuntimeError, NotImplementedError) as exc:
        raise ValueError("Invalid Word archive") from exc


def path_for(key):
    area, name = key.split("/")
    if area not in AREAS or str(UUID(name)) != name:
        raise ValueError("Invalid storage key")
    target = (ROOT / area / name).resolve()
    if not target.is_relative_to(ROOT):
        raise ValueError("Invalid storage path")
    return target


def allocate(area):
    key = f"{area}/{uuid4()}"
    target = path_for(key)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    return key, target


def save_stream(stream):
    key, target = allocate("originals")
    sha = hashlib.sha256()
    size = 0
    try:
        with target.open("xb") as output:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("Upload exceeds the configured size limit")
                sha.update(chunk)
                output.write(chunk)
        mime, pages = inspect(target)
        return key, mime, pages, size, sha.hexdigest()
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def inspect(path):
    with path.open("rb") as stream:
        is_pdf = stream.read(5) == b"%PDF-"
    if is_pdf:
        with pdf_lock, pymupdf.open(path, filetype="pdf") as pdf:
            if pdf.is_encrypted or pdf.metadata.get("encryption") or pdf.is_repaired or not 0 < len(pdf) <= MAX_PAGES:
                raise ValueError("PDF is damaged, protected or exceeds page limits")
            for page in pdf:
                if not 0 < page.rect.width <= 5000 or not 0 < page.rect.height <= 5000:
                    raise ValueError("Unsupported PDF page dimensions")
            return "application/pdf", len(pdf)
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(path) as image:
            mime = IMAGE_TYPES.get(image.format)
            frames = getattr(image, "n_frames", 1)
            if not mime or not 0 < frames <= MAX_PAGES:
                raise ValueError("Unsupported image")
            pixels = 0
            for index in range(frames):
                image.seek(index)
                pixels += image.width * image.height
                if image.width * image.height > MAX_PIXELS or pixels > MAX_PIXELS * 4:
                    raise ValueError("Image exceeds pixel limits")
                image.load()
            return mime, frames


def render_page(path, mime, index, maximum):
    if mime == "application/pdf":
        with pdf_lock, pymupdf.open(path, filetype="pdf") as pdf:
            return render_pdf_page(pdf[index], maximum)
    from io import BytesIO

    with Image.open(path) as image:
        image.seek(index)
        frame = ImageOps.exif_transpose(image).convert("RGBA")
        frame.thumbnail((maximum, maximum))
        canvas = Image.new("RGB", frame.size, "white")
        canvas.paste(frame, mask=frame.getchannel("A"))
        with BytesIO() as buffer:
            canvas.save(buffer, format="JPEG", quality=92)
            return buffer.getvalue()


def render_pdf_page(page, maximum):
    scale = min(2.5, maximum / max(page.rect.width, page.rect.height))
    return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).tobytes("jpeg")


def append_image(pdf, jpeg):
    with pymupdf.open(stream=jpeg, filetype="jpeg") as image:
        with pymupdf.open(stream=image.convert_to_pdf(), filetype="pdf") as page:
            pdf.insert_pdf(page)


def source_pdf(db, pages, destination, *, max_bytes=None):
    assemble_source_pdf(db, pages, destination, preserve_pdf=True)
    if max_bytes is not None and destination.stat().st_size >= max_bytes:
        assemble_source_pdf(db, pages, destination, preserve_pdf=False)


def assemble_source_pdf(db, pages, destination, *, preserve_pdf):
    from .db import Upload

    with pdf_lock, pymupdf.open() as pdf:
        for upload_id, assignments in groupby(pages, key=lambda page: page[0]):
            upload = db.get(Upload, UUID(upload_id))
            path = path_for(upload.storage_key)
            indices = [number - 1 for _, number in assignments]
            if upload.mime_type != "application/pdf":
                for index in indices:
                    append_image(pdf, render_page(path, upload.mime_type, index, 2300))
                continue
            with pymupdf.open(path, filetype="pdf") as original:
                # Flatten pages with annotations or widgets to retain their visible
                # appearances using the same rendering path as earlier snapshots.
                native = {index for index in indices if preserve_pdf
                          and not (original[index].first_annot or original[index].first_widget)}
                last_native = next((index for index in reversed(indices) if index in native), None)
                for index in indices:
                    if index in native:
                        pdf.insert_pdf(original, from_page=index, to_page=index, links=False,
                                       annots=False, widgets=False, final=index == last_native)
                    else:
                        original_page = original[index]
                        flattened = pdf.new_page(width=original_page.rect.width, height=original_page.rect.height)
                        flattened.insert_image(flattened.rect, stream=render_pdf_page(original_page, 2300))
        pdf.save(destination, garbage=3, deflate=True)
