from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml import parse_xml
from PIL import Image
import pymupdf

from apps.api.app import quality, storage
from apps.api.app.corrections import printed_fields
from apps.api.app.segmentation import Boundary, Group, Segments, segment
from scripts.compare_translations import evaluate, score


def structured(*pages, review=False):
    return Segments(groups=[Group(title="Synthetic certificate", category="certificate", pages=list(group),
                                  review=review, front_back=False, evidence="Synthetic evidence") for group in pages])


class GroupingQualityTests(unittest.TestCase):
    def classify(self, count, *responses):
        request = Mock(side_effect=responses)
        render = Mock(return_value=b"synthetic upload image")
        pages = [["upload", index] for index in range(1, count + 1)]
        groups = segment(pages, render, request)
        self.assertEqual([page for group in groups for page in group.pages], pages)
        calls = [(operation, [item["detail"] for item in content if item["type"] == "input_image"])
                 for (content, _, operation), _ in request.call_args_list]
        return groups, calls

    def test_clear_batch_uses_one_low_detail_request(self):
        groups, calls = self.classify(3, structured([1, 2], [3]))
        self.assertEqual(calls, [("segmentation", ["low"] * 3)])
        self.assertEqual([group.review for group in groups], [False, False])

    def test_invalid_order_and_duplicate_pages_fall_back_to_ordered_review(self):
        groups, calls = self.classify(3, structured([2, 1], [3]), structured([1, 2], [2, 3]))
        self.assertEqual(calls, [("segmentation", ["low"] * 3), ("segmentation_detail", ["high"] * 3)])
        self.assertTrue(groups[0].review)
        self.assertEqual(groups[0].metadata["source"], "invalid_assignment")

    def test_refined_grouping_preserves_explicit_ambiguity(self):
        groups, _ = self.classify(3, structured([1, 2, 3], review=True), structured([1], [2, 3]))
        self.assertEqual([group.review for group in groups], [True, True])

    def test_boundary_distinguishes_clear_continuations_separation_and_ambiguity(self):
        for relationship, count, review in (("same", 1, False), ("separate", 2, False), ("uncertain", 2, True)):
            with self.subTest(relationship=relationship):
                groups, calls = self.classify(9, structured(range(1, 9)), structured([1]),
                                               Boundary(relationship=relationship))
                self.assertEqual(len(groups), count)
                self.assertTrue(all(group.review == review for group in groups))
                self.assertEqual(calls[-1], ("segmentation_boundary", ["high", "high"]))


class TranslationQualityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def source(self, *lines):
        path = self.root / "source.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=500, height=700)
            for position, text in enumerate(lines):
                page.insert_text((72, 72 + position * 24), text)
            pdf.save(path)
        return path

    def draft(self, *paragraphs, table=None, highlighted=None):
        document = Document()
        for text in paragraphs:
            document.add_paragraph(text)
        if table:
            cells = document.add_table(rows=1, cols=2).rows[0].cells
            cells[0].text, cells[1].text = table
        if highlighted:
            document.add_paragraph().add_run(highlighted).font.highlight_color = WD_COLOR_INDEX.YELLOW
        buffer = BytesIO()
        document.save(buffer)
        return buffer.getvalue()

    def test_frozen_snapshot_keeps_text_geometry_order_and_image_uploads(self):
        source = self.source("Synthetic PDF page")
        other = self.root / "rotated.pdf"
        with pymupdf.open() as pdf:
            for text in ("First page", "Second page"):
                page = pdf.new_page(width=420, height=610)
                page.insert_text((72, 72), text)
                page.set_rotation(90)
            pdf.save(other)
        scan = self.root / "scan.png"
        Image.new("RGB", (200, 300), "white").save(scan)
        paths = {uuid4(): path for path in (source, other, scan)}
        ids = list(paths)
        destination = self.root / "snapshot.pdf"

        class Uploads:
            def get(self, _model, identifier):
                path = paths[identifier]
                return SimpleNamespace(storage_key=path, mime_type="application/pdf" if path.suffix == ".pdf" else "image/png")

        with patch.object(storage, "path_for", side_effect=lambda path: path):
            storage.source_pdf(Uploads(), [[str(ids[1]), 2], [str(ids[0]), 1], [str(ids[1]), 1], [str(ids[2]), 1]], destination)
        with pymupdf.open(destination) as pdf:
            self.assertEqual([page.get_text().strip() for page in pdf], ["Second page", "Synthetic PDF page", "First page", ""])
            self.assertEqual((pdf[0].rect.width, pdf[0].rect.height, pdf[0].rotation), (610, 420, 90))
            self.assertEqual((pdf[1].rect.width, pdf[1].rect.height), (500, 700))
            self.assertFalse(pdf[1].get_images())
            self.assertTrue(pdf[3].get_images())

    def test_exact_numeric_checks_preserve_zeroes_and_table_associations(self):
        source = self.source("Citizenship No: 000712", "Issue Date: 2080/02/07", "Total Amount: NPR 12,000.50")
        draft = self.draft("Issue Date: 2080/02/07 B.S.", "Total Amount: NPR 12000.50",
                           table=("Citizenship Number", "000712"))
        self.assertEqual(quality.verification_regions(source, draft).regions, [])
        self.assertEqual(quality.field("नागरिकता नं: ०००७१२"), ("citizenship number", "000712"))
        self.assertEqual(quality.field("जन्म मिति: २०८०/०२/०७"), ("date of birth", "2080/02/07"))

    def test_positioned_fields_are_checked_once_and_keep_their_own_highlighting(self):
        document = Document()
        anchor = document.add_paragraph("Certificate No: 004201").add_run()
        box_content = """
            <w:txbxContent>
                <w:p><w:r><w:t>Citizenship No: 000712</w:t></w:r></w:p>
                <w:p><w:r><w:rPr><w:highlight w:val="yellow"/></w:rPr>
                    <w:t>Full Name: Synthetic Example</w:t></w:r></w:p>
            </w:txbxContent>"""
        anchor._r.append(parse_xml(f"""
            <mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
                xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
                xmlns:v="urn:schemas-microsoft-com:vml">
                <mc:Choice Requires="wps"><wps:txbx>{box_content}</wps:txbx></mc:Choice>
                <mc:Fallback><w:pict><v:rect><v:textbox>{box_content}</v:textbox></v:rect></w:pict></mc:Fallback>
            </mc:AlternateContent>"""))
        buffer = BytesIO()
        document.save(buffer)
        data = buffer.getvalue()
        source = self.source("Certificate No: 004201", "Citizenship No: 000712")
        self.assertEqual(quality.verification_regions(source, data).regions, [])
        self.assertEqual(printed_fields(data), {"citizenship_number": ["000712"], "full_name": [None]})
        self.assertEqual(score(data, {"highlighted": ["Synthetic Example"]})["highlighted"], (1, 1))

    def test_missing_mismatched_or_highlighted_fields_send_crops_with_page_provenance(self):
        source = self.source("Citizenship No: 000712", "Issue Date: 2080/02/07", "Total Amount: NPR 12000.50")
        draft = self.draft("Citizenship No: 712", highlighted="Issue Date: 2080/02/07")
        regions = quality.verification_regions(source, draft).regions
        self.assertEqual(len(regions), 2)
        self.assertIn("Source page 1", regions[0]["text"])
        self.assertIn("citizenship number, issue date, total amount", regions[0]["text"])
        self.assertNotIn("000712", regions[0]["text"])
        self.assertEqual(regions[1]["detail"], "high")

    def test_unsupported_layout_and_repeated_labels_use_full_review(self):
        for lines in (("Unsupported field: 0001",), ("Citizenship No: 0001", "Citizenship No: 0002")):
            with self.subTest(lines=lines):
                self.assertIsNone(quality.verification_regions(self.source(*lines), self.draft("Citizenship No: 0001")))

    def test_scanned_page_uses_full_review_even_with_text_layer(self):
        source = self.root / "scan.pdf"
        scan = BytesIO()
        Image.new("RGB", (400, 500), "white").save(scan, format="PNG")
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=400, height=500)
            page.insert_image(page.rect, stream=scan.getvalue())
            page.insert_text((60, 70), "Citizenship No: 000712")
            pdf.save(source)
        self.assertIsNone(quality.verification_regions(source, self.draft("Citizenship No: 000712")))

    def test_comparison_reports_field_highlight_and_provider_usage_without_source_text(self):
        source = self.source("Certificate No: 000712")
        expected = {"fields": ["Certificate Number: 000712"], "required_text": ["Synthetic heading"], "highlighted": ["—"]}
        draft = self.draft("Synthetic heading", "Certificate No: 000712", highlighted="—")
        self.assertTrue(all(passed == count for passed, count in score(draft, expected).values()))

        def mocked(args, **kwargs):
            args.output.write_bytes(draft)
            kwargs["report_usage"]("translation", "synthetic", SimpleNamespace(input_tokens=1000, output_tokens=100), 1.0)

        with patch("scripts.compare_translations.engine.run", mocked):
            result = evaluate([(expected, source)], "synthetic", "off", {"synthetic": [2, 0.1, 10]}, 0.03)
        self.assertEqual(result["accepted"], 1)
        self.assertEqual(result["estimated_cost_per_accepted_document_usd"], 0.033)
        self.assertEqual(result["tokens"]["input"], 1000)
        self.assertNotIn("000712", repr(result))
