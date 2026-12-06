from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from apps.api.app.formats import MATCH_TOLERANCE, format_distance, source_signature


def sample_form(*, variant=1, fill="Synthetic value", scale=1, offset=0, scanned=False):
    with pymupdf.open() as document:
        page = document.new_page(width=600 * scale + offset, height=800 * scale + offset)

        def coordinate(x, y):
            return x * scale + offset, y * scale + offset

        rows = [140, 230, 330, 430, 540] if variant == 1 else [140, 215, 300, 385, 470, 540]
        for y in rows:
            page.draw_line(coordinate(70, y), coordinate(530, y), width=2.3 * scale)
        for x in (70, 225, 530):
            page.draw_line(coordinate(x, rows[0]), coordinate(x, rows[-1]), width=2.3 * scale)
        page.insert_text(coordinate(100, 185), "Synthetic form", fontsize=14 * scale)
        page.insert_text(coordinate(248, 280), fill, fontsize=21 * scale)
        if not scanned:
            return document.tobytes()
        bitmap = page.get_pixmap(matrix=pymupdf.Matrix(1.6, 1.6)).tobytes("jpeg", jpg_quality=80)
        with pymupdf.open() as raster:
            scanned_page = raster.new_page(width=page.rect.width, height=page.rect.height)
            scanned_page.insert_image(scanned_page.rect, stream=bitmap)
            return raster.tobytes()


class FormSignatureTests(unittest.TestCase):
    def signature(self, content):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "form.pdf"
            path.write_bytes(content)
            return source_signature(path)

    def test_form_matches_with_different_values_scan_and_crop(self):
        digital = self.signature(sample_form(fill="Synthetic value Alpha"))
        scan = self.signature(sample_form(fill="Different contents Beta", scale=0.85, offset=30, scanned=True))
        self.assertIsNotNone(digital)
        self.assertIsNotNone(scan)
        self.assertLessEqual(format_distance(digital, scan), MATCH_TOLERANCE)
        self.assertNotIn("value", repr(scan))

    def test_distinct_form_editions_and_layout_without_ruling(self):
        base = self.signature(sample_form())
        changed = self.signature(sample_form(variant=2, scanned=True))
        self.assertIsNotNone(changed)
        self.assertIsNone(format_distance(base, changed))
        with pymupdf.open() as document:
            document.new_page().insert_text((40, 100), "Synthetic unstructured record")
            self.assertIsNone(self.signature(document.tobytes()))
