import re
from statistics import median_low

from PIL import Image
import pymupdf

from .storage import pdf_lock


INK_RUN = re.compile(rb"\x01+(?:\x00{1,2}\x01+)*")
MATCH_TOLERANCE = 2
AMBIGUITY_TOLERANCE = 4


def rulings(image, minimum):
    width, height = image.size
    pixels = image.tobytes()
    bands = []
    for axis in range(height):
        row = pixels[axis * width:(axis + 1) * width]
        for run in INK_RUN.finditer(row):
            start, stop = run.span()
            length = stop - start
            if length < minimum or run[0].count(b"\x01") < length * 0.85:
                continue
            for band in reversed(bands):
                previous_axis, previous_start, previous_stop = band[-1]
                if axis - previous_axis <= 2 and (abs(start - previous_start) <= 5 and abs(stop - previous_stop) <= 5):
                    band.append((axis, start, stop))
                    break
            else:
                bands.append([(axis, start, stop)])
    return sorted(tuple(map(median_low, zip(*band))) for band in bands if band[-1][0] - band[0][0] <= 12)


def page_signature(image):
    width, height = image.size
    binary = image.point([1 if value < 155 else 0 for value in range(256)])
    horizontal = rulings(binary, width * 0.31)
    vertical = rulings(binary.transpose(Image.Transpose.TRANSPOSE), height * 0.19)
    if not (3 <= len(horizontal) <= 55 and 2 <= len(vertical) <= 55):
        return None

    def crosses(first, second):
        axis, start, stop = first
        other_axis, other_start, other_stop = second
        return start - 4 <= other_axis <= stop + 4 and other_start - 4 <= axis <= other_stop + 4

    horizontal = [line for line in horizontal if sum(crosses(line, other) for other in vertical) >= 2]
    vertical = [line for line in vertical if sum(crosses(line, other) for other in horizontal) >= 2]
    if len(horizontal) < 3 or len(vertical) < 2:
        return None

    left = min([line[0] for line in vertical] + [line[1] for line in horizontal])
    right = max([line[0] for line in vertical] + [line[2] for line in horizontal])
    top = min([line[0] for line in horizontal] + [line[1] for line in vertical])
    bottom = max([line[0] for line in horizontal] + [line[2] for line in vertical])
    grid_width, grid_height = right - left, bottom - top
    if grid_width < width * 0.35 or grid_height < height * 0.2:
        return None

    def coordinate(value, offset, span):
        return round(100 * (value - offset) / span)

    return {"aspect": round(100 * grid_width / grid_height),
            "horizontal": [[coordinate(axis, top, grid_height), coordinate(begin, left, grid_width),
                            coordinate(end, left, grid_width)] for axis, begin, end in horizontal],
            "vertical": [[coordinate(axis, left, grid_width), coordinate(begin, top, grid_height),
                          coordinate(end, top, grid_height)] for axis, begin, end in vertical]}


def source_signature(source):
    """Describe stable rulings without retaining pixels, OCR text or field values."""
    result = []
    try:
        with pdf_lock, pymupdf.open(source, filetype="pdf") as pdf:
            if not 1 <= len(pdf) <= 8:
                return None
            for page in pdf:
                scale = 640 / max(page.rect.width, page.rect.height)
                pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, annots=False)
                image = Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)
                signature = page_signature(image)
                if signature is None:
                    return None
                result.append(signature)
    except (OSError, RuntimeError, ValueError):
        return None
    return {"version": 1, "pages": result}


def format_distance(first, second):
    if first["version"] != second["version"] or len(first["pages"]) != len(second["pages"]):
        return None
    distance = 0
    for a, b in zip(first["pages"], second["pages"]):
        distance = max(distance, abs(a["aspect"] - b["aspect"]) / 2)
        for direction in ("horizontal", "vertical"):
            left, right = a[direction], b[direction]
            if len(left) != len(right):
                return None
            for line, counterpart in zip(left, right):
                distance = max(distance, *(abs(x - y) for x, y in zip(line, counterpart)))
    return distance
