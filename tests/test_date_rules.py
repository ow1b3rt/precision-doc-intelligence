from datetime import date
from io import BytesIO
from types import SimpleNamespace
import unittest

from docx import Document
from docx.enum.text import WD_COLOR_INDEX

from apps.api.app import profiles, quality
from date_rules import apply_ad_dates, calendar_day, with_ad_dates


class CalendarRuleTests(unittest.TestCase):
    def test_date_conversion_from_published_calendar_anchors(self):
        # Nepal Rastra Bank's 2080 holiday calendar lists these two dates.
        self.assertEqual(with_ad_dates("2080/01/01 B.S."), "2023-04-14 A.D.")
        self.assertEqual(with_ad_dates("२०८०/०१/२२\u00a0B.S."), "2023-05-05 A.D.")
        self.assertEqual(with_ad_dates("वि.सं. २०८०/०१/२२"), "2023-05-05 A.D.")
        self.assertEqual(with_ad_dates("01-01-2080 B.S."), "2023-04-14 A.D.")

    def test_untagged_and_ad_dates_are_preserved_and_unconvertible_bs_dates_are_masked(self):
        text = "ID 2080/01/01, 2023-04-14 A.D., 2080/01 B.S., 2080/0?/12 B.S., 2080/02/33 B.S., 1901/01/01 B.S."
        self.assertEqual(with_ad_dates(text), "ID 2080/01/01, 2023-04-14 A.D., —, —, —, —")

    def test_word_conversion_preserves_runs_and_uncertainty_including_header_footer_and_table(self):
        word = Document()
        paragraph = word.add_paragraph("Issued ")
        paragraph.add_run("2080/01/01").bold = True
        paragraph.add_run(" B.S.")
        paragraph.add_run(" (2023-04-15 A.D.)")
        paragraph.add_run("; Source A.D. 2023-04-16.")
        uncertainty = word.add_paragraph()
        uncertainty.add_run("2080/01/22").font.highlight_color = WD_COLOR_INDEX.YELLOW
        uncertainty.add_run(" B.S.")
        word.add_paragraph("Start 2080/01 B.S.; End 2080/01/22 B.S.")
        adjacent = word.add_paragraph()
        adjacent.add_run("— ").font.highlight_color = WD_COLOR_INDEX.YELLOW
        adjacent.add_run("2080/01/01 B.S.")
        table = word.add_table(1, 1)
        table.cell(0, 0).text = "2080/01/22 B.S."
        word.sections[0].header.paragraphs[0].text = "2080/01/01 B.S."
        word.sections[0].footer.paragraphs[0].text = "2080/01/22 B.S."
        buffer = BytesIO()
        word.save(buffer)
        rendered = apply_ad_dates(buffer.getvalue())
        result = Document(BytesIO(rendered))
        self.assertEqual(result.paragraphs[0].text, "Issued 2023-04-14 A.D.; Source A.D. 2023-04-16.")
        self.assertTrue(result.paragraphs[0].runs[1].bold)
        self.assertEqual(result.paragraphs[1].text, "—")
        self.assertEqual(next(run for run in result.paragraphs[1].runs if run.text).font.highlight_color, WD_COLOR_INDEX.YELLOW)
        partial = result.paragraphs[2]
        self.assertEqual(partial.text, "Start —; End 2023-05-05 A.D.")
        self.assertEqual([run.text for run in partial.runs if run.font.highlight_color == WD_COLOR_INDEX.YELLOW], ["—"])
        adjacent = result.paragraphs[3]
        self.assertEqual(adjacent.text, "— 2023-04-14 A.D.")
        self.assertIsNone(adjacent.runs[1].font.highlight_color)
        self.assertEqual(result.tables[0].cell(0, 0).text, "2023-05-05 A.D.")
        self.assertEqual(result.sections[0].header.paragraphs[0].text, "2023-04-14 A.D.")
        self.assertEqual(result.sections[0].footer.paragraphs[0].text, "2023-05-05 A.D.")
        self.assertEqual(apply_ad_dates(rendered), rendered)

    def test_profile_and_targeted_checks_use_the_original_calendar_evidence(self):
        original = "2080/01/01 B.S."
        with_ad = with_ad_dates(original)
        extraction = profiles.Extraction(facts=[profiles.ExtractedFact(section="identity", field="date_of_birth",
                                         label="Birth date", value=original, page=1)])
        job = SimpleNamespace(id=None, payload={"pages": [["synthetic", 1]]})
        fact, = profiles.profile_facts(extraction, job)
        self.assertEqual(fact.extracted_value, original)
        self.assertEqual(profiles.compare_facts([fact], {"date_of_birth": "2023-04-14 A.D."}), [])
        self.assertEqual(len(profiles.compare_facts([fact], {"date_of_birth": "2023-04-15 A.D."})), 1)
        self.assertEqual(calendar_day(with_ad), date(2023, 4, 14))
        self.assertEqual(quality.field("Date of birth: " + original), ("date of birth", "2080/01/01"))
