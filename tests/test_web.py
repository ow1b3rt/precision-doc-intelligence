import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4
from zipfile import ZipFile

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pymupdf
from docx import Document as Word
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml import parse_xml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.pool import StaticPool

from apps.api.app import main, profiles, quality, security, storage, worker
from apps.api.app.db import Base, Document, Job, LayoutTemplate, Person, SourcePage, Translation, User, now
from apps.api.app.security import ORIGIN, passwords
from scripts import index_approved_layouts
from test_layout_formats import sample_form


class RedisPipeline:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def incr(self, *args):
        return self

    def expire(self, *args, **kwargs):
        return self

    def execute(self):
        return [1, True]


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hash = passwords.hash("Synthetic password 123")

    def setUp(self):
        postgres = os.getenv("NDI_TEST_POSTGRES_URL")
        if postgres:
            schema = f"ndi_test_{uuid4().hex}"
            admin = create_engine(postgres)
            self.addCleanup(admin.dispose)
            with admin.begin() as connection:
                connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            def drop_test_schema():
                with admin.begin() as connection:
                    connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            self.addCleanup(drop_test_schema)
            db = create_engine(postgres, connect_args={"options": f"-csearch_path={schema}"})
        else:
            db = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(db.dispose)
        Base.metadata.create_all(db)
        sessions = main.Session
        self.enterContext(patch.object(sessions, "kw", {**sessions.kw, "bind": db}))
        self.enterContext(patch.object(security.redis, "pipeline", return_value=RedisPipeline()))
        self.enterContext(patch.object(storage, "ROOT", Path(self.enterContext(tempfile.TemporaryDirectory()))))
        with sessions.begin() as session:
            session.add_all(User(username=name, display_name=name, role=role, password_hash=self.hash)
                            for name, role in (("alice", "admin"), ("bob", "translator")))
        self.alice = self.login("alice")
        self.bob = self.login("bob")

    def login(self, name):
        client = self.enterContext(TestClient(main.app))
        result = client.post("/api/v1/auth/login", headers={"Origin": ORIGIN},
                             json={"username": name, "password": "Synthetic password 123"})
        self.assertEqual(result.status_code, 200)
        client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": client.cookies[security.CSRF_COOKIE]})
        return client

    def identify_review_group(self, person=None, *, auto=True, verify=True, page_count=1):
        if person is None:
            person = self.alice.post("/api/v1/people", json={"full_name": "Synthetic Workspace"}).json()["id"]
        with pymupdf.open() as pdf:
            for number in range(page_count):
                pdf.new_page().insert_text((72, 72), f"Synthetic {uuid4()} page {number + 1}")
            data = pdf.tobytes()
        uploaded = self.alice.post(f"/api/v1/people/{person}/uploads", data={"auto": auto, "verify": verify},
                                   files={"files": ("sample.pdf", data, "application/pdf")})
        self.assertEqual(uploaded.status_code, 202, uploaded.text)
        job = uploaded.json()["job_id"]
        with patch.object(worker, "OpenAI") as provider:
            provider.return_value.__enter__.return_value.responses.parse.return_value = SimpleNamespace(
                model="synthetic", usage=None, output_parsed=None)
            worker.process(job)
        group = next(row for row in self.alice.get(f"/api/v1/people/{person}/documents").json()
                     if row["pages"][0][0] == uploaded.json()["uploads"][0])
        self.assertEqual(group["grouping_status"], "REVIEW_REQUIRED")
        self.assertEqual(group["translation_preferences"], {"auto": auto, "verify": verify})
        return person, group

    def confirm(self, person, *groups, translation="auto", client=None):
        return (client or self.alice).post(f"/api/v1/people/{person}/confirm-grouping", json={
            "documents": [{key: group[key] for key in ("id", "revision")} for group in groups],
            "translation": translation,
        })

    def translation_jobs(self, person):
        with main.Session() as db:
            return db.scalars(select(Job).where(Job.person_id == UUID(person), Job.job_type == "translation")).all()

    def bob_workspace(self):
        with main.Session.begin() as db:
            bob = db.scalar(select(User).where(User.username == "bob"))
            person = Person(created_by=bob.id, translator_id=bob.id, full_name="Other Workspace")
            db.add(person)
            db.flush()
            return str(person.id)

    def confirmed_document(self, client=None, person=None, *, category="land", page_count=1, source_bytes=None):
        client = client or self.alice
        if person is None:
            person = (self.bob_workspace() if client is self.bob else
                      client.post("/api/v1/people", json={"full_name": "Synthetic Workspace"}).json()["id"])
        data = source_bytes
        if data is None:
            with pymupdf.open() as pdf:
                for index in range(page_count):
                    pdf.new_page().insert_text((72, 72), f"Synthetic {uuid4()} page {index + 1}")
                data = pdf.tobytes()
        uploaded = self.alice.post(f"/api/v1/people/{person}/uploads", data={"single": True, "auto": False},
                                   files={"files": ("source.pdf", data, "application/pdf")})
        self.assertEqual(uploaded.status_code, 202, uploaded.text)
        worker.process(uploaded.json()["job_id"])
        def document():
            return next(row for row in client.get(f"/api/v1/people/{person}/documents").json()
                        if row["pages"][0][0] == uploaded.json()["uploads"][0])
        group = document()
        response = client.post(f"/api/v1/people/{person}/group", json={"replaces": [group["id"]], "groups": [
            {"title": "Synthetic source", "document_type": category, "pages": group["pages"]}], "translation": "none"})
        self.assertEqual(response.status_code, 200, response.text)
        return person, document()

    def test_person_profile_extracts_and_reviews_evidence_without_cross_workspace_access(self):
        person, first = self.confirmed_document(page_count=2)
        _, second = self.confirmed_document(person=person)
        other_person, foreign = self.confirmed_document(client=self.bob)
        endpoint = f"/api/v1/people/{person}/profile"
        def request(*groups):
            return {"documents": [{key: group[key] for key in ("id", "revision")} for group in groups]}
        self.assertEqual(self.bob.get(endpoint).status_code, 404)
        self.assertEqual(self.bob.post(endpoint + "/extractions", json=request(first)).status_code, 404)
        self.assertEqual(self.alice.post(endpoint + "/extractions", json=request(first, foreign)).status_code, 404)
        self.assertEqual(self.alice.get(endpoint).json()["extractions"], [])
        self.assertEqual(self.alice.post(endpoint + "/extractions", json=request({**first, "revision": 99})).status_code, 409)
        initial = self.alice.post(endpoint + "/extractions", json=request(first, second))
        self.assertEqual(initial.status_code, 202, initial.text)
        jobs = initial.json()["jobs"]
        self.assertEqual(len(jobs), 2)
        self.assertEqual(self.alice.post(endpoint + "/extractions", json=request(first, second)).json()["jobs"], [])
        with patch.object(worker.process, "apply_async") as send:
            worker.dispatch()
        self.assertEqual({args.kwargs["queue"] for args in send.call_args_list if args.kwargs["args"][0] in jobs}, {"provider"})

        def extract(section, field, label, value, page):
            return profiles.ExtractedFact(section=section, field=field, label=label, value=value, page=page)
        facts = [
            [extract("identity", "citizenship_number", "ID", "00071", 2),
             extract("property", "other", "Plot 18 area", "2 ropani", 1),
             extract("property", "other", "Registration date", "2080/01/22 B.S.", 1)],
            [extract("identity", "citizenship_number", "Number", "00072", 1)],
        ]
        with patch.object(worker, "OpenAI") as provider:
            client = provider.return_value.__enter__.return_value
            client.files.create.return_value.id = "synthetic-profile-source"
            client.responses.parse.side_effect = [SimpleNamespace(model="synthetic", usage=None,
                output_parsed=profiles.Extraction(facts=items)) for items in facts]
            for job in jobs:
                worker.process(job)
            self.assertEqual(client.responses.parse.call_count, 2)
            self.assertTrue(all("Calendar rule for all dates" in call.kwargs["instructions"]
                                for call in client.responses.parse.call_args_list))
            self.assertEqual(client.with_options.return_value.files.delete.call_count, 2)
        profile = self.alice.get(endpoint).json()
        sections = {section["id"]: section for section in profile["sections"]}
        self.assertEqual(list(sections), list(profiles.SECTIONS))
        identity = {fact["value"]: fact for fact in sections["identity"]["facts"]}
        evidence = identity["00071"]
        self.assertEqual((evidence["label"], evidence["source"]["upload_id"], evidence["source"]["page"]),
                         ("Citizenship number", first["pages"][0][0], 2))
        self.assertTrue(all(row["conflict"] for row in identity.values()))
        property_values = {row["label"]: row["value"] for row in sections["property"]["facts"]}
        self.assertEqual(property_values, {"Plot 18 area": "2 ropani", "Registration date": "2023-05-05 A.D."})
        self.assertEqual(sections["identity"]["confirmed"], [])
        suffix = f"/facts/{evidence['id']}/review"
        self.assertEqual(self.bob.post(f"/api/v1/people/{other_person}/profile" + suffix,
                                       json={"status": "CONFIRMED"}).status_code, 404)
        self.assertEqual(self.alice.post(endpoint + suffix, json={"status": "CONFIRMED", "value": "000710"}).status_code, 200)
        self.assertEqual(self.alice.post(endpoint + f"/facts/{identity['00072']['id']}/review",
                                         json={"status": "DISMISSED"}).status_code, 200)
        saved = self.alice.get(endpoint).json()["sections"][0]
        confirmed, = saved["confirmed"]
        self.assertEqual((confirmed["value"], confirmed["conflict"]), ("000710", False))
        self.assertEqual(next(row for row in saved["facts"] if row["id"] == evidence["id"])["extracted_value"], "00071")
        self.assertEqual(self.alice.post(endpoint + "/extractions", json=request(first, second)).json()["jobs"], [])
        regrouped = self.alice.post(f"/api/v1/people/{person}/group", json={"replaces": [first["id"]], "groups": [
            {"title": "Renamed group", "document_type": "land", "pages": list(reversed(first["pages"]))}], "translation": "none"})
        self.assertEqual(regrouped.status_code, 200)
        pinned = next(row["source"] for row in self.alice.get(endpoint).json()["sections"][0]["facts"] if row["id"] == evidence["id"])
        self.assertEqual((pinned["page"], pinned["revision"], pinned["current_revision"]), (2, first["revision"], first["revision"] + 1))

    def test_invalid_profile_evidence_fails_atomically(self):
        person, group = self.confirmed_document()
        endpoint = f"/api/v1/people/{person}/profile"
        job, = self.alice.post(endpoint + "/extractions", json={"documents": [{"id": group["id"],
            "revision": group["revision"]}]}).json()["jobs"]
        invalid = profiles.Extraction(facts=[profiles.ExtractedFact(section="identity", field="full_name",
            label="Name", value="Synthetic Person", page=page) for page in (1, 2)])
        with patch.object(worker, "OpenAI") as provider:
            provider.return_value.__enter__.return_value.responses.parse.return_value = SimpleNamespace(
                model="synthetic", usage=None, output_parsed=invalid)
            worker.process(job)
        profile = self.alice.get(endpoint).json()
        self.assertEqual(profile["extractions"][0]["status"], "FAILED")
        self.assertTrue(all(not group["facts"] for group in profile["sections"]))

    def test_translation_extracts_profile_and_checks_only_confirmed_independent_values(self):
        person, first = self.confirmed_document()
        _, next_doc = self.confirmed_document(person=person, page_count=2)
        other_person, other_doc = self.confirmed_document(client=self.bob)
        endpoint = f"/api/v1/people/{person}/profile"
        seen_notes = []
        payload = {"facts": []}

        def run(args, **kwargs):
            name, instructions, accept = kwargs["draft_artifact"]
            self.assertEqual(name, "profile.json")
            self.assertIn("separate artifacts", instructions)
            self.assertNotIn("000001", kwargs["system_prompt"] + instructions)
            accept(json.dumps(payload).encode())
            seen_notes.append(kwargs["review_context"]())
            word = Word()
            word.add_paragraph("Synthetic translated document")
            word.save(args.output)
            return {"usage": [("synthetic", None)], "verification": "completed" if args.verify else "disabled"}

        def translate(client, document, value, *, page=1, verify=False):
            payload["facts"] = [{"section": "identity", "field": "citizenship_number", "label": "Citizenship number",
                                 "value": value, "page": page}]
            queued = client.post(f"/api/v1/documents/{document['id']}/translate", json={"verify": verify})
            self.assertEqual(queued.status_code, 202, queued.text)
            return queued.json()["id"]

        def approve(client, profile_endpoint):
            fact = client.get(profile_endpoint).json()["sections"][0]["facts"][0]
            self.assertEqual(client.post(profile_endpoint + f"/facts/{fact['id']}/review", json={"status": "CONFIRMED"}).status_code, 200)

        with patch.object(worker.engine, "run", run), patch.object(worker, "preview", return_value=None), patch.object(worker, "OpenAI") as provider:
            worker.process(translate(self.alice, first, "000001"))
            approve(self.alice, endpoint)
            worker.process(translate(self.bob, other_doc, "099999"))
            approve(self.bob, f"/api/v1/people/{other_person}/profile")
            job = translate(self.alice, next_doc, "000002", page=2, verify=True)
            selection = {"documents": [{"id": next_doc["id"], "revision": next_doc["revision"]}]}
            self.assertEqual(self.alice.post(endpoint + "/extractions", json=selection).json()["jobs"], [])
            worker.process(job)
            provider.assert_not_called()
        self.assertEqual(seen_notes[:2], ["", ""])
        self.assertIn('"previously_confirmed_value": "000001"', seen_notes[2])
        self.assertIn('"source_pages": [2]', seen_notes[2])
        self.assertNotIn("099999", seen_notes[2])
        profile = self.alice.get(endpoint).json()
        values = {fact["value"]: fact for fact in profile["sections"][0]["facts"]}
        self.assertEqual(values["000002"]["source"]["page"], 2)
        self.assertTrue(values["000002"]["conflict"])
        self.assertEqual(values["000002"]["review_status"], "PROPOSED")
        self.assertEqual(self.alice.post(endpoint + "/extractions", json=selection).json()["jobs"], [])
        version, = self.alice.get(f"/api/v1/documents/{next_doc['id']}/translations").json()
        self.assertEqual((version["profile_status"], version["profile_conflicts"]), ("EXTRACTED", 1))

    def test_bad_automatic_profile_keeps_docx_and_queues_extraction_without_user_action(self):
        person, document = self.confirmed_document()
        endpoint = f"/api/v1/people/{person}/profile"
        job = self.alice.post(f"/api/v1/documents/{document['id']}/translate", json={"verify": False}).json()["id"]

        def run(args, **kwargs):
            kwargs["draft_artifact"][2](b'{"facts":[{"page":0}]}')
            word = Word()
            word.add_paragraph("Synthetic translated document")
            word.save(args.output)
            return {"usage": [("synthetic", None)]}

        with patch.object(worker.engine, "run", run), patch.object(worker, "preview", return_value=None):
            worker.process(job)
        self.assertEqual(self.alice.get(f"/api/v1/jobs/{job}").json()["status"], "SUCCEEDED")
        version, = self.alice.get(f"/api/v1/documents/{document['id']}/translations").json()
        self.assertEqual(version["profile_status"], "FALLBACK_QUEUED")
        self.assertEqual(self.alice.get(f"/api/v1/translations/{version['id']}/download").status_code, 200)
        profile = self.alice.get(endpoint).json()
        self.assertEqual(profile["extractions"][0]["status"], "QUEUED")
        self.assertTrue(all(not section["facts"] for section in profile["sections"]))
        fallback = profile["extractions"][0]["job_id"]
        with main.Session() as db:
            self.assertEqual(db.get(Job, UUID(fallback)).payload, {"pages": document["pages"], "revision": document["revision"]})
        duplicate = self.alice.post(endpoint + "/extractions", json={"documents": [{"id": document["id"], "revision": document["revision"]}]})
        self.assertEqual(duplicate.json()["jobs"], [])
        recovered = profiles.Extraction(facts=[profiles.ExtractedFact(section="identity", field="full_name",
                                        label="Full name", value="Synthetic Person", page=1)])
        with patch.object(worker, "OpenAI") as provider:
            provider.return_value.__enter__.return_value.responses.parse.return_value = SimpleNamespace(
                model="synthetic", usage=None, output_parsed=recovered)
            worker.process(fallback)
        profile = self.alice.get(endpoint).json()
        self.assertEqual(profile["extractions"][0]["status"], "SUCCEEDED")
        fact, = profile["sections"][0]["facts"]
        self.assertEqual((fact["value"], fact["review_status"]), ("Synthetic Person", "PROPOSED"))

    def test_layout_templates_are_versioned_content_free_and_owner_scoped(self):
        person, source = self.confirmed_document()
        same_owner, target = self.confirmed_document()
        foreign_person, foreign = self.confirmed_document(client=self.bob)
        _, wrong_category = self.confirmed_document(category="academic")
        original_value = "Private synthetic owner value"
        new_value = "New synthetic owner value"

        def form(text, rows, width):
            from docx.shared import Inches

            doc = Word()
            doc.sections[0].page_width = Inches(width)
            doc.add_paragraph("Synthetic land record", style="Title")
            table = doc.add_table(rows=rows, cols=2)
            table.cell(0, 0).text = "Registered owner"
            table.cell(0, 1).text = text
            return doc

        def corrected(word):
            stream = io.BytesIO()
            word.save(stream)
            response = self.alice.post(f"/api/v1/documents/{source['id']}/corrected-translation",
                                       files={"file": ("synthetic.docx", stream.getvalue())})
            self.assertEqual(response.status_code, 201, response.text)
            return response.json()["id"]

        exemplar = corrected(form(original_value, 1, 7))
        route = f"/api/v1/translations/{exemplar}/layout-template"
        self.assertEqual(self.alice.post(route, json={"name": "Synthetic standard"}).status_code, 409)
        self.assertEqual(self.bob.post(route, json={"name": "Blocked"}).status_code, 404)
        self.alice.post(f"/api/v1/translations/{exemplar}/review", json={"status": "APPROVED"}).raise_for_status()
        template = self.alice.post(route, json={"name": "Synthetic standard"}).json()
        self.assertEqual(template["version"], 1)
        self.assertEqual(self.alice.post(route, json={"name": "Synthetic standard"}).json()["id"], template["id"])
        other = corrected(form(original_value, 2, 7))
        self.alice.post(f"/api/v1/translations/{other}/review", json={"status": "APPROVED"}).raise_for_status()
        variant = self.alice.post(f"/api/v1/translations/{other}/layout-template", json={"name": "Synthetic standard"}).json()
        self.assertEqual(variant["version"], 2)
        self.assertNotEqual(variant["id"], template["id"])
        self.assertEqual(self.bob.get(f"/api/v1/people/{foreign_person}/layout-templates").json(), [])
        self.assertEqual(self.bob.get(f"/api/v1/people/{person}/layout-templates").status_code, 404)
        listed = self.alice.get(f"/api/v1/people/{same_owner}/layout-templates?document_type=land").json()
        self.assertCountEqual([row["id"] for row in listed], [template["id"], variant["id"]])
        options = {"layout_template_id": template["id"], "verify": False}
        self.assertEqual(self.bob.post(f"/api/v1/documents/{foreign['id']}/translate", json=options).status_code, 404)
        self.assertEqual(self.alice.post(f"/api/v1/documents/{wrong_category['id']}/translate", json=options).status_code, 409)
        with main.Session() as db:
            self.assertNotIn(original_value, str(db.get(LayoutTemplate, UUID(template["id"])).layout))

        translation_url = f"/api/v1/documents/{target['id']}/translate"
        def run(args, **kwargs):
            self.assertIn("reusable editable Word layout", kwargs["system_prompt"])
            self.assertNotIn(original_value, kwargs["system_prompt"])
            form(new_value, 1, 8).save(args.output)
            return {"usage": [("synthetic", None)]}

        for chosen, expected in ((template, "APPLIED"), (variant, "NEEDS_REVIEW")):
            job = self.alice.post(translation_url, json={**options, "layout_template_id": chosen["id"]}).json()["id"]
            with patch.object(worker.engine, "run", run), patch.object(worker, "preview", return_value=None):
                worker.process(job)
            version = self.alice.get(f"/api/v1/documents/{target['id']}/translations").json()[0]
            self.assertEqual((version["layout_template_id"], version["layout_status"]), (chosen["id"], expected))
            downloaded = self.alice.get(f"/api/v1/translations/{version['id']}/download").content
            rendered = Word(io.BytesIO(downloaded))
            self.assertEqual(rendered.tables[0].cell(0, 1).text, new_value)
            self.assertEqual(rendered.sections[0].page_width.inches, 7 if expected == "APPLIED" else 8)

    def test_translation_recognizes_approved_formats_and_saves_new_candidates(self):
        person, first = self.confirmed_document(source_bytes=sample_form(fill="Synthetic exemplar"))
        _, before_approval = self.confirmed_document(person=person, source_bytes=sample_form(fill="Synthetic second instance"))
        same_owner, after_approval = self.confirmed_document(category="Lal Purja", source_bytes=sample_form(
            fill="Synthetic scanned owner", scale=0.85, offset=30, scanned=True))
        _, new_edition = self.confirmed_document(person=person, source_bytes=sample_form(variant=2))
        foreign_person, foreign = self.confirmed_document(client=self.bob, source_bytes=sample_form())

        def translate(client, document, *, rows=1, width=7, expect_template=False):
            from docx.shared import Inches

            word = Word()
            word.sections[0].page_width = Inches(width)
            word.add_paragraph("Synthetic land record", style="Title")
            word.add_table(rows, 2).cell(0, 1).text = "Synthetic current values"

            def run(args, **kwargs):
                self.assertEqual("reusable editable Word layout" in kwargs["system_prompt"], expect_template)
                self.assertNotIn("Synthetic exemplar", kwargs["system_prompt"])
                if kwargs["draft_artifact"]:
                    kwargs["draft_artifact"][2](b'{"facts":[]}')
                word.save(args.output)
                return {"usage": [("synthetic", None)]}

            response = client.post(f"/api/v1/documents/{document['id']}/translate", json={"verify": False})
            self.assertEqual(response.status_code, 202, response.text)
            with patch.object(worker.engine, "run", run), patch.object(worker, "preview", return_value=None):
                worker.process(response.json()["id"])
            self.assertEqual(client.get(f"/api/v1/jobs/{response.json()['id']}").json()["status"], "SUCCEEDED")
            return client.get(f"/api/v1/documents/{document['id']}/translations").json()[0]

        prototype = translate(self.alice, first)
        self.assertEqual((prototype["layout_candidate_status"], prototype["layout_version"], prototype["layout_status"]),
                         ("CANDIDATE", 1, None))
        self.assertEqual(self.alice.get(f"/api/v1/people/{person}/layout-templates").json(), [])
        pending = translate(self.alice, before_approval)
        self.assertEqual((pending["layout_candidate_status"], pending["layout_version"]), ("CANDIDATE", 1))
        self.alice.post(f"/api/v1/translations/{prototype['id']}/review", json={"status": "APPROVED"}).raise_for_status()
        approved, = self.alice.get(f"/api/v1/people/{same_owner}/layout-templates?document_type=land").json()
        result = translate(self.alice, after_approval, width=8, expect_template=True)
        self.assertEqual((result["layout_template_id"], result["layout_status"], result["layout_version"]),
                         (approved["id"], "APPLIED", 1))
        data = self.alice.get(f"/api/v1/translations/{result['id']}/download").content
        visible = Word(io.BytesIO(data))
        self.assertEqual(visible.sections[0].page_width.inches, 7)
        self.assertEqual(visible.tables[0].cell(0, 1).text, "Synthetic current values")
        edition = translate(self.alice, new_edition, rows=2)
        self.assertEqual((edition["layout_candidate_status"], edition["layout_version"], edition["layout_template_id"]),
                         ("CANDIDATE", 2, None))
        independent = translate(self.bob, foreign)
        self.assertEqual((independent["layout_candidate_status"], independent["layout_version"]), ("CANDIDATE", 1))
        self.assertEqual(self.bob.get(f"/api/v1/people/{foreign_person}/layout-templates").json(), [])

    def test_index_reuses_legacy_template_after_matching_an_approved_exemplar(self):
        person, source = self.confirmed_document(source_bytes=sample_form())
        word = Word()
        word.add_paragraph("Synthetic historic translation")
        word.add_table(1, 2).cell(0, 0).text = "Synthetic field"
        stream = io.BytesIO()
        word.save(stream)
        version = self.alice.post(f"/api/v1/documents/{source['id']}/corrected-translation",
                                  files={"file": ("historic.docx", stream.getvalue())}).json()["id"]
        with main.Session.begin() as db:
            db.get(Translation, UUID(version)).review_status = "APPROVED"
        saved = self.alice.post(f"/api/v1/translations/{version}/layout-template", json={"name": "Existing layout"}).json()
        with patch("sys.argv", ["index_approved_layouts"]), patch("builtins.print"):
            index_approved_layouts.main()
        with main.Session() as db:
            template, = db.scalars(select(LayoutTemplate)).all()
            self.assertEqual((str(template.id), template.version), (saved["id"], 1))
            self.assertIsNotNone(template.source_signature)
            self.assertEqual(db.get(Translation, UUID(version)).layout_candidate_id, template.id)
        self.assertEqual(self.alice.get(f"/api/v1/people/{person}/layout-templates").json(), [saved])

    def test_confirm_existing_group_queues_and_produces_docx_without_regrouping(self):
        person, group = self.identify_review_group(page_count=2)
        document_id = UUID(group["id"])
        word = Word()
        word.add_paragraph("Synthetic translation")
        with main.Session.begin() as db:
            row = db.get(Document, document_id)
            row.revision = group["revision"] = 3
            source_ids = db.scalars(select(SourcePage.id).where(SourcePage.document_id == document_id)).all()
            db.add(Translation(document_id=document_id, version=1, source_revision=2,
                               source_pages=group["pages"][:1], model="manual", prompt_hash="",
                               verification_enabled=False, review_status="APPROVED", docx_storage_key="synthetic"))
        self.assertEqual(self.translation_jobs(person), [])
        self.assertEqual(self.alice.post(f"/api/v1/documents/{document_id}/translate", json={"verify": False}).status_code, 409)
        self.assertEqual(self.alice.get(f"/api/v1/documents/{document_id}/preview").status_code, 200)
        with patch.object(worker, "OpenAI") as provider, patch.object(worker.engine, "run") as engine:
            confirmed = self.confirm(person, group)
            self.assertEqual(confirmed.status_code, 200, confirmed.text)
            queued, = confirmed.json()["jobs"]
            self.assertEqual(self.confirm(person, group, translation="always").json()["jobs"], [])
            self.assertEqual(self.alice.post(f"/api/v1/documents/{document_id}/translate", json={"verify": False}).status_code, 409)
            provider.assert_not_called()
            engine.assert_not_called()
        job, = self.translation_jobs(person)
        self.assertEqual(str(job.id), queued)
        self.assertEqual(job.payload, {"pages": group["pages"], "revision": 3, "verify": True})
        def translate(args, **kwargs):
            self.assertTrue(args.verify)
            self.assertIs(quality.verification_regions, kwargs["verification_plan"])
            word.save(args.output)
            return {"usage": [("synthetic", None)], "verification": "field_checks"}
        with (patch.dict(os.environ, {"VERIFICATION_MODE": "targeted"}),
              patch.object(worker.engine, "run", translate), patch.object(worker, "preview", return_value=None)):
            worker.process(queued)
        rows = self.alice.get(f"/api/v1/people/{person}/documents").json()
        self.assertEqual((rows[0]["grouping_status"], rows[0]["processing"], rows[0]["latest"]["review_status"]),
                         ("CONFIRMED", "SUCCEEDED", "UNREVIEWED"))
        self.assertEqual((rows[0]["pages"], rows[0]["revision"]), (group["pages"], 3))
        versions = self.alice.get(f"/api/v1/documents/{document_id}/translations").json()
        self.assertEqual([(row["version"], row["source_revision"], row["review_status"]) for row in versions],
                         [(2, 3, "UNREVIEWED"), (1, 2, "APPROVED")])
        self.assertEqual([row["verification_method"] for row in versions], ["field_checks", None])
        self.assertTrue(self.alice.get(f"/api/v1/translations/{versions[0]['id']}/download").content.startswith(b"PK"))
        with main.Session() as db:
            self.assertCountEqual(db.scalars(select(SourcePage.id).where(SourcePage.document_id == document_id)).all(), source_ids)
            prior = db.get(Translation, UUID(versions[1]["id"]))
            self.assertEqual(prior.source_pages, group["pages"][:1])

    def test_bulk_confirmation_is_atomic_authorized_and_uses_saved_options(self):
        person, auto = self.identify_review_group(verify=False)
        _, manual = self.identify_review_group(person, auto=False, verify=True)
        other_person, foreign = self.identify_review_group()
        self.assertEqual(self.confirm(person, auto, client=self.bob).status_code, 404)
        self.assertEqual(self.confirm(person, auto, foreign).status_code, 404)
        self.assertEqual(self.confirm(person, auto, auto).status_code, 422)
        self.assertEqual(self.confirm(person, auto, {**manual, "revision": 99}).status_code, 409)
        self.assertEqual(self.translation_jobs(person), [])
        self.assertEqual(self.translation_jobs(other_person), [])
        self.assertTrue(all(row["grouping_status"] == "REVIEW_REQUIRED"
                            for row in self.alice.get(f"/api/v1/people/{person}/documents").json()))
        with main.Session.begin() as db:
            db.add(User(username="admin", display_name="Admin", role="admin", password_hash=self.hash))
        admin = self.login("admin")
        response = self.confirm(person, auto, manual, translation="always", client=admin)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["jobs"]), 2)
        self.assertEqual({str(job.document_id): job.payload["verify"] for job in self.translation_jobs(person)},
                         {auto["id"]: False, manual["id"]: True})

    def test_confirmation_only_and_legacy_preferences(self):
        person, manual = self.identify_review_group(auto=False)
        _, confirm_only = self.identify_review_group(person)
        _, legacy = self.identify_review_group(person)
        _, unknown = self.identify_review_group(person)
        _, archived = self.identify_review_group(person)
        self.alice.post(f"/api/v1/documents/{archived['id']}/archive")
        self.assertEqual(self.confirm(person, archived).status_code, 409)
        with main.Session.begin() as db:
            db.get(Document, UUID(legacy["id"])).classification_metadata = {"source": "invalid_assignment"}
            row = db.get(Document, UUID(unknown["id"]))
            row.classification_metadata = None
            row.created_at = now()
        self.assertEqual(self.confirm(person, manual).json()["jobs"], [])
        self.assertEqual(self.confirm(person, confirm_only, translation="none").json()["jobs"], [])
        self.assertEqual(self.confirm(person, unknown).json()["jobs"], [])
        self.assertEqual(len(self.confirm(person, legacy).json()["jobs"]), 1)
        job, = self.translation_jobs(person)
        self.assertEqual((str(job.document_id), job.payload["verify"]), (legacy["id"], True))

    def test_provider_usage_survives_failed_translation_attempt(self):
        person, group = self.identify_review_group()
        job, = self.confirm(person, group).json()["jobs"]

        def fail_after_draft(_args, **kwargs):
            usage = SimpleNamespace(input_tokens=35, output_tokens=12,
                                    input_tokens_details=SimpleNamespace(cached_tokens=7),
                                    output_tokens_details=SimpleNamespace(reasoning_tokens=5))
            kwargs["report_usage"]("translation", "synthetic", usage, 1.25)
            raise RuntimeError("Synthetic artifact failure")

        with patch.object(worker.engine, "run", fail_after_draft):
            worker.process(job)
        self.assertEqual(self.alice.get(f"/api/v1/jobs/{job}").json()["status"], "FAILED")
        self.assertEqual(self.alice.get(f"/api/v1/documents/{group['id']}/translations").json(), [])
        usage, = self.alice.get("/api/v1/usage").json()
        self.assertEqual((usage["attempt_number"], usage["processing_duration_ms"], usage["reasoning_tokens"],
                          usage["cached_input_tokens"], usage["job_id"]), (1, 1250, 5, 7, job))
        self.assertEqual(self.bob.get("/api/v1/usage").json(), [])

    def test_regroup_retains_preferences_for_split_and_allows_manual_only(self):
        person, group = self.identify_review_group(page_count=2)
        edit = {"replaces": [group["id"]], "expected_revisions": {group["id"]: group["revision"]}, "groups": [
            {"title": f"Page {page[1]}", "pages": [page]} for page in reversed(group["pages"])
        ]}
        corrected = self.alice.post(f"/api/v1/people/{person}/group", json=edit)
        self.assertEqual(corrected.status_code, 200, corrected.text)
        self.assertEqual(self.alice.post(f"/api/v1/people/{person}/group", json=edit).status_code, 409)
        jobs = self.translation_jobs(person)
        self.assertEqual(len(jobs), 2)
        self.assertEqual({str(job.document_id): job.payload for job in jobs}, dict(zip(corrected.json()["documents"], [
            {"pages": group["pages"][1:], "revision": 2, "verify": True},
            {"pages": group["pages"][:1], "revision": 1, "verify": True},
        ])))
        _, unchanged = self.identify_review_group(person)
        corrected = self.alice.post(f"/api/v1/people/{person}/group", json={"replaces": [unchanged["id"]], "groups": [
            {"title": "Renamed", "pages": unchanged["pages"]}], "translation": "none"})
        self.assertEqual(corrected.status_code, 200, corrected.text)
        self.assertEqual(corrected.json()["jobs"], [])
        saved = next(row for row in self.alice.get(f"/api/v1/people/{person}/documents").json() if row["id"] == unchanged["id"])
        self.assertEqual((saved["revision"], saved["pages"], saved["grouping_status"]),
                         (unchanged["revision"], unchanged["pages"], "CONFIRMED"))

    @unittest.skipUnless(os.getenv("NDI_TEST_POSTGRES_URL"), "Requires PostgreSQL row locks")
    def test_concurrent_confirmation_and_translation_retry_are_serialized(self):
        person, group = self.identify_review_group()

        def race(*actions):
            barrier = Barrier(len(actions))
            def start(action):
                barrier.wait(timeout=5)
                return action()
            with ThreadPoolExecutor(max_workers=len(actions)) as executor:
                return list(executor.map(start, actions))

        responses = race(lambda: self.confirm(person, group), lambda: self.confirm(person, group, translation="always"))
        self.assertEqual([response.status_code for response in responses], [200, 200])
        self.assertEqual(sum(len(response.json()["jobs"]) for response in responses), 1)
        job, = self.translation_jobs(person)
        self.assertEqual(self.alice.post(f"/api/v1/jobs/{job.id}/cancel").status_code, 200)
        responses = race(lambda: self.alice.post(f"/api/v1/jobs/{job.id}/retry"),
                         lambda: self.alice.post(f"/api/v1/documents/{group['id']}/translate", json={"verify": True}))
        self.assertCountEqual([response.status_code for response in responses], [202, 409])
        self.assertCountEqual([item.status for item in self.translation_jobs(person)], ["CANCELLED", "QUEUED"])

    def test_session_csrf_and_workspace_ownership(self):
        self.assertEqual(TestClient(main.app).get("/api/v1/people").status_code, 401)
        self.assertEqual(self.alice.post("/api/v1/people", headers={"Origin": "https://elsewhere.invalid"},
                                        json={"full_name": "Synthetic Person"}).status_code, 403)
        self.assertEqual(self.alice.post("/api/v1/people", headers={"X-CSRF-Token": ""},
                                        json={"full_name": "Synthetic Person"}).status_code, 403)
        person = self.alice.post("/api/v1/people", json={"full_name": "Synthetic Person"}).json()
        self.assertEqual(self.bob.get(f"/api/v1/people/{person['id']}").status_code, 404)
        self.assertEqual(self.alice.post("/api/v1/auth/logout").status_code, 200)
        self.assertEqual(self.alice.get("/api/v1/auth/me").status_code, 401)

    def test_student_translation_and_review_are_scoped_to_assignments(self):
        def staff(role, name):
            response = self.alice.post("/api/v1/accounts", json={
                "role": role, "username": name, "display_name": name, "password": "Synthetic password 123",
            })
            self.assertEqual(response.status_code, 201, response.text)
            return response.json()["id"], self.login(name)

        consultancy_id, consultancy = staff("consultancy", "consultancy")
        outsider_id, outsider = staff("consultancy", "other-consultancy")
        second_id, second_translator = staff("translator", "second-translator")
        account_data = {"role": "reviewer", "username": "blocked", "display_name": "Blocked",
                        "password": "Synthetic password 123"}
        self.assertEqual(consultancy.post("/api/v1/accounts", json=account_data).status_code, 403)

        def student(name):
            response = consultancy.post("/api/v1/students", json={
                "full_name": name, "notes": "Internal notes",
                "account": {"username": name.upper(), "password": "Synthetic password 123"},
            })
            self.assertEqual(response.status_code, 201, response.text)
            return response.json()["id"]

        first, second = student("student-one"), student("student-two")
        with main.Session() as db:
            assignments = [str(db.get(Person, UUID(item)).translator_id) for item in (first, second)]
        self.assertNotEqual(assignments[0], assignments[1])
        translator, other_translator = ((second_translator, self.bob) if assignments[0] == second_id
                                        else (self.bob, second_translator))
        student_client = self.login("student-one")
        self.assertEqual([row["id"] for row in student_client.get("/api/v1/students").json()], [first])
        workspace = f"/api/v1/students/{first}"
        directory = "/api/v1/consultancies"
        self.assertEqual({row["id"]: row["student_count"] for row in self.alice.get(directory).json()},
                         {consultancy_id: 2, outsider_id: 0})
        self.assertEqual([(row["id"], row["student_count"]) for row in translator.get(directory).json()],
                         [(consultancy_id, 1)])
        self.assertEqual([row["id"] for row in translator.get(f"/api/v1/students?consultancy_id={consultancy_id}").json()],
                         [first])
        self.assertEqual(translator.get(f"{directory}/{outsider_id}").status_code, 404)
        self.assertEqual(translator.get(f"/api/v1/students?consultancy_id={outsider_id}").status_code, 404)
        self.assertEqual(student_client.get(directory).status_code, 403)
        self.assertEqual(consultancy.get(directory).status_code, 403)
        self.assertNotIn("notes", student_client.get(workspace).json())
        self.assertEqual(outsider.get(workspace).status_code, 404)
        self.assertEqual(other_translator.get(workspace).status_code, 404)

        def identify(client, title, *, single):
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((72, 72), title)
                response = client.post(workspace + "/uploads", data={"single": single, "auto": True},
                                       files={"files": ("source.pdf", pdf.tobytes(), "application/pdf")})
            self.assertEqual(response.status_code, 202, response.text)
            with patch.object(worker, "OpenAI") as provider:
                provider.return_value.__enter__.return_value.responses.parse.return_value = SimpleNamespace(
                    model="synthetic", usage=None, output_parsed=None)
                worker.process(response.json()["job_id"])
            return next(row for row in translator.get(workspace + "/documents").json()
                        if row["pages"][0][0] == response.json()["uploads"][0])

        pending = identify(student_client, "Student source", single=False)
        confirmed = identify(consultancy, "Consultancy source", single=True)
        self.assertEqual(self.confirm(first, pending, translation="always", client=translator).json()["jobs"], [])
        self.assertEqual(self.translation_jobs(first), [])

        def translate(document):
            endpoint = f"/api/v1/documents/{document['id']}/translate"
            self.assertEqual(student_client.post(endpoint, json={}).status_code, 403)
            response = translator.post(endpoint, json={"verify": False})
            self.assertEqual(response.status_code, 202, response.text)

            def draft(args, **kwargs):
                word = Word()
                word.add_paragraph("Synthetic translation")
                word.save(args.output)
                return {"usage": [("synthetic", None)]}

            with patch.object(worker.engine, "run", draft), patch.object(worker, "preview", return_value=None):
                worker.process(response.json()["id"])
            version, = translator.get(f"/api/v1/documents/{document['id']}/translations").json()
            return f"/api/v1/translations/{version['id']}"

        translation = translate(pending)
        self.assertEqual(consultancy.get(translation + "/download").status_code, 404)
        self.assertEqual(student_client.post(workspace + "/export", json={}).status_code, 409)
        self.assertEqual(translator.post(translation + "/review", json={"status": "APPROVED"}).status_code, 403)
        self.assertFalse(translator.post(translation + "/submit-review").json()["reviewer_assigned"])
        self.assertEqual([row["id"] for row in self.alice.get("/api/v1/students?assignment=reviewer").json()], [first])
        first_reviewer_id, reviewer_one = staff("reviewer", "reviewer-one")
        second_reviewer_id, reviewer_two = staff("reviewer", "reviewer-two")
        self.assertTrue(translator.post(translation + "/submit-review").json()["reviewer_assigned"])
        reviewer_id = next(row["reviewer_id"] for row in self.alice.get(workspace + "/documents").json()
                           if row["id"] == pending["id"])
        self.assertIn(reviewer_id, [first_reviewer_id, second_reviewer_id])
        reviewer, other_reviewer = ((reviewer_one, reviewer_two) if reviewer_id == first_reviewer_id
                                    else (reviewer_two, reviewer_one))
        self.assertEqual(other_reviewer.get(translation + "/source").status_code, 404)
        self.assertEqual(other_reviewer.get(directory).json(), [])
        self.assertEqual(reviewer.get(translation + "/source").status_code, 200)
        self.assertEqual(reviewer.get(f"{directory}/{consultancy_id}").json()["student_count"], 1)
        self.assertEqual([row["id"] for row in reviewer.get(f"/api/v1/students?consultancy_id={consultancy_id}").json()],
                         [first])
        self.assertEqual(reviewer.get(workspace + "/uploads").status_code, 403)
        source_upload = pending["pages"][0][0]
        self.assertEqual(reviewer.get(f"/api/v1/uploads/{source_upload}/download").status_code, 404)
        self.assertEqual([row["id"] for row in reviewer.get(workspace + "/documents").json()], [pending["id"]])
        self.assertEqual(translator.post(f"/api/v1/documents/{pending['id']}/translate", json={}).status_code, 409)

        other_version = translate(confirmed)
        self.assertTrue(translator.post(other_version + "/submit-review").json()["reviewer_assigned"])
        self.assertEqual(reviewer.get(other_version + "/source").status_code, 404)
        self.assertEqual(other_reviewer.get(other_version + "/source").status_code, 200)
        self.assertEqual(reviewer.post(translation + "/review", json={"status": "CORRECTION_REQUIRED"}).status_code, 422)
        self.assertEqual(reviewer.post(translation + "/review", json={
            "status": "CORRECTION_REQUIRED", "notes": "Check the source date.",
        }).status_code, 200)
        self.assertEqual(consultancy.get(translation + "/download").status_code, 404)
        word, stream = Word(), io.BytesIO()
        word.add_paragraph("Corrected synthetic translation")
        word.save(stream)
        corrected = translator.post(f"/api/v1/documents/{pending['id']}/corrected-translation",
                                    data={"base_version_id": translation.rsplit("/", 1)[1]},
                                    files={"file": ("corrected.docx", stream.getvalue())})
        self.assertEqual(corrected.status_code, 201, corrected.text)
        version = f"/api/v1/translations/{corrected.json()['id']}"
        self.assertTrue(translator.post(version + "/submit-review").json()["reviewer_assigned"])
        self.assertEqual(other_reviewer.post(version + "/review", json={"status": "APPROVED"}).status_code, 404)
        self.assertEqual(reviewer.post(version + "/review", json={"status": "APPROVED"}).status_code, 200)
        for client in (consultancy, student_client):
            rows = {row["id"]: row for row in client.get(workspace + "/documents").json()}
            self.assertEqual(rows[pending["id"]]["latest"]["id"], corrected.json()["id"])
            self.assertIsNone(rows[confirmed["id"]]["latest"])
            self.assertEqual(client.get(version + "/download").status_code, 200)
            self.assertEqual(client.get(other_version + "/download").status_code, 404)
        self.assertEqual(outsider.get(version + "/download").status_code, 404)
        export = student_client.post(workspace + "/export", json={})
        self.assertEqual(export.status_code, 202, export.text)
        with main.Session() as db:
            self.assertEqual(db.get(Job, UUID(export.json()["id"])).payload["translations"], [corrected.json()["id"]])
        self.assertEqual(self.alice.patch(f"/api/v1/documents/{confirmed['id']}/reviewer",
                                          json={"assignee_id": reviewer_id}).status_code, 200)
        self.assertEqual(other_reviewer.get(other_version + "/download").status_code, 404)
        self.assertEqual(reviewer.get(other_version + "/download").status_code, 200)
        self.assertEqual(self.alice.post(other_version + "/review", json={"status": "APPROVED"}).status_code, 200)
        self.assertEqual(student_client.get(other_version + "/download").status_code, 200)

    def test_student_without_an_available_translator_can_be_assigned_later(self):
        with main.Session.begin() as db:
            translator = db.scalar(select(User).where(User.username == "bob"))
            translator.is_active = False
            translator_id = str(translator.id)
        self.alice.post("/api/v1/accounts", json={
            "role": "consultancy", "username": "consultancy", "display_name": "Consultancy",
            "password": "Synthetic password 123",
        }).raise_for_status()
        consultancy = self.login("consultancy")
        body = {"full_name": "Synthetic Student",
                "account": {"username": "waiting-student", "password": "Synthetic password 123"}}
        created = consultancy.post("/api/v1/students", json=body)
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(consultancy.post("/api/v1/students", json=body).status_code, 409)
        identifier = created.json()["id"]
        queue = "/api/v1/students?assignment=translator"
        self.assertEqual([row["id"] for row in self.alice.get(queue).json()], [identifier])
        assignment = f"/api/v1/students/{identifier}/translator"
        put = {"assignee_id": translator_id}
        self.assertEqual(consultancy.patch(assignment, json=put).status_code, 403)
        self.assertEqual(self.alice.patch(assignment, json=put).status_code, 422)
        self.alice.patch(f"/api/v1/accounts/{translator_id}", json={"active": True}).raise_for_status()
        self.alice.patch(assignment, json=put).raise_for_status()
        self.assertEqual(self.alice.get(queue).json(), [])
        self.assertEqual(self.bob.get(f"/api/v1/students/{identifier}").status_code, 200)

    def test_upload_group_translate_review_export(self):
        person = self.alice.post("/api/v1/people", json={"full_name": "Synthetic Person"}).json()["id"]
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((72, 72), "SYNTHETIC")
            data = pdf.tobytes()
        bad = self.alice.post(f"/api/v1/people/{person}/uploads", files={"files": ("test.pdf", b"garbage", "application/pdf")})
        self.assertEqual(bad.status_code, 422)
        response = self.alice.post(f"/api/v1/people/{person}/uploads", data={"single": "true", "auto": "false"},
                                   files={"files": ("sample.pdf", data, "application/pdf")})
        self.assertEqual(response.status_code, 202, response.text)
        job = response.json()["job_id"]
        worker.process(job)
        self.assertEqual(self.alice.get(f"/api/v1/jobs/{job}").json()["status"], "SUCCEEDED")
        upload = self.alice.get(f"/api/v1/people/{person}/uploads").json()[0]
        doc = self.alice.get(f"/api/v1/people/{person}/documents").json()[0]
        upload_id, document_id = upload["id"], doc["id"]
        for path in [f"/uploads/{upload_id}/download", f"/uploads/{upload_id}/pages/1",
                     f"/documents/{document_id}/preview", f"/documents/{document_id}/translations", f"/jobs/{job}"]:
            self.assertEqual(self.bob.get("/api/v1" + path).status_code, 404, path)
        duplicate = self.alice.post(f"/api/v1/people/{person}/uploads", files={"files": ("copy.pdf", data, "application/pdf")})
        self.assertEqual(len(duplicate.json()["duplicates"]), 1)
        queued = self.alice.post(f"/api/v1/documents/{document_id}/translate", json={"verify": False})
        self.assertEqual(queued.status_code, 202)
        word = Word()
        word.add_paragraph("Synthetic translation.")
        def mocked_translation(args, **kwargs):
            word.save(args.output)
            usage = SimpleNamespace(input_tokens=10, output_tokens=5,
                                    input_tokens_details=SimpleNamespace(cached_tokens=0))
            kwargs["report_usage"]("translation", "synthetic", usage, 0.1)
            return {"usage": [("synthetic", usage)]}
        def fake_preview(source):
            key, target = storage.allocate("previews")
            target.write_bytes(data)
            return key
        with patch.object(worker.engine, "run", mocked_translation), patch.object(worker, "preview", side_effect=FileNotFoundError):
            worker.process(queued.json()["id"])
        versions = self.alice.get(f"/api/v1/documents/{document_id}/translations").json()
        self.assertEqual(len(versions), 1, self.alice.get(f"/api/v1/jobs/{queued.json()['id']}").text)
        translation = versions[0]["id"]
        self.assertFalse(versions[0]["has_preview"])
        self.assertEqual(self.bob.get(f"/api/v1/translations/{translation}/preview").status_code, 404)
        self.assertEqual(self.bob.get(f"/api/v1/translations/{translation}/download").status_code, 404)
        self.assertTrue(self.alice.get(f"/api/v1/translations/{translation}/download").content.startswith(b"PK"))
        preview_url = f"/api/v1/translations/{translation}/preview"
        self.assertEqual(self.bob.post(preview_url).status_code, 404)
        preview_job = self.alice.post(preview_url)
        self.assertEqual(preview_job.status_code, 202)
        self.assertEqual(self.alice.post(preview_url).status_code, 409)
        with patch.object(worker.engine, "run") as engine, patch.object(worker, "preview", fake_preview):
            worker.process(preview_job.json()["id"])
            engine.assert_not_called()
        self.assertEqual(self.alice.get(f"/api/v1/jobs/{preview_job.json()['id']}").json()["status"], "SUCCEEDED")
        self.assertTrue(self.alice.get(preview_url).content.startswith(b"%PDF"))
        self.assertEqual(self.alice.post(f"/api/v1/translations/{translation}/review",
                                         json={"status": "APPROVED"}).json()["review_status"], "APPROVED")
        stream = io.BytesIO()
        word.add_paragraph("Issue date 2080/01/01 B.S.")
        word.save(stream)
        corrected = self.alice.post(f"/api/v1/documents/{document_id}/corrected-translation",
                                    files={"file": ("corrected.docx", stream.getvalue())}).json()
        self.assertEqual(corrected["version"], 2)
        downloaded = self.alice.get(f"/api/v1/translations/{corrected['id']}/download").content
        self.assertEqual(Word(io.BytesIO(downloaded)).paragraphs[-1].text, "Issue date 2023-04-14 A.D.")
        export = self.alice.post(f"/api/v1/people/{person}/export", json={}).json()["id"]
        worker.process(export)
        self.assertEqual(self.bob.get(f"/api/v1/jobs/{export}/download").status_code, 404)
        self.assertTrue(self.alice.get(f"/api/v1/jobs/{export}/download").content.startswith(b"PK"))
        self.assertEqual(self.bob.get("/api/v1/notifications").json(), [])
        self.assertEqual(self.bob.get("/api/v1/usage").json(), [])
        self.assertTrue(self.alice.get("/api/v1/notifications").json())
        self.assertEqual(len(self.alice.get("/api/v1/usage").json()), 1)
        self.assertEqual(main.event_snapshot(self.bob.cookies[security.COOKIE]), [])
        self.assertTrue(main.event_snapshot(self.alice.cookies[security.COOKIE]))

    def test_corrected_docx_confirms_only_unique_current_profile_evidence(self):
        person, source = self.confirmed_document(category="citizenship")
        _, next_source = self.confirmed_document(person=person, category="citizenship")
        _, foreign = self.confirmed_document(client=self.bob, category="citizenship")
        endpoint = f"/api/v1/documents/{source['id']}"
        profile = f"/api/v1/people/{person}/profile"

        def word(name, number, repeated=False):
            doc = Word()
            doc.add_paragraph(f"Full name: {name}")
            cells = doc.add_table(1, 2).rows[0].cells
            cells[0].text, cells[1].text = "Citizenship no.", number
            if repeated:
                doc.add_paragraph(f"Full name: {name}")
            return doc

        def run(args, **kwargs):
            entries = [
                {"section": "identity", "field": "full_name", "label": "Full name", "value": "Synthetic Rame", "page": 1},
                {"section": "identity", "field": "citizenship_number", "label": "Citizenship number", "value": "0012", "page": 1},
            ]
            kwargs["draft_artifact"][2](json.dumps({"facts": entries}).encode())
            word("Synthetic Rame", "0012").save(args.output)
            return {"usage": [("synthetic", None)]}

        job = self.alice.post(endpoint + "/translate", json={"verify": False}).json()["id"]
        with patch.object(worker.engine, "run", run), patch.object(worker, "preview", return_value=None):
            worker.process(job)
        base = self.alice.get(endpoint + "/translations").json()[0]

        def upload(doc, version=None, url=endpoint, client=self.alice):
            stream = io.BytesIO()
            doc.save(stream)
            return client.post(url + "/corrected-translation", data={"base_version_id": version} if version else {},
                               files={"file": ("corrected.docx", stream.getvalue())})

        self.assertEqual(upload(word("Other", "0021"), base["id"], f"/api/v1/documents/{foreign['id']}", self.bob).status_code, 404)
        ambiguous = upload(word("Synthetic Rama", "0012", repeated=True), base["id"]).json()["id"]
        self.assertEqual(self.alice.get(f"/api/v1/translations/{ambiguous}/corrections").json()["changes"], [])
        revised = upload(word("Synthetic Rama", "0021"), base["id"])
        self.assertEqual(revised.status_code, 201, revised.text)
        correction = f"/api/v1/translations/{revised.json()['id']}/corrections"
        result = self.alice.get(correction).json()
        self.assertEqual(result["base_version"], base["version"])
        self.assertEqual(len(result["changes"]), 2)
        name = next(change for change in result["changes"] if change["label"] == "Full name")
        self.assertEqual((name["before"], name["after"], name["upload_id"], name["page"]),
                         ("Synthetic Rame", "Synthetic Rama", *source["pages"][0]))
        self.assertEqual(self.bob.get(correction).status_code, 404)
        confirm = f"{correction}/{name['fact_id']}/confirm"
        self.assertEqual(self.bob.post(confirm).status_code, 404)
        self.assertEqual(self.alice.post(confirm).json()["value"], "Synthetic Rama")
        self.assertEqual(self.alice.post(confirm).status_code, 200)
        facts = self.alice.get(profile).json()["sections"][0]["facts"]
        saved = next(fact for fact in facts if fact["key"] == "full_name")
        self.assertEqual((saved["value"], saved["extracted_value"], saved["review_status"]),
                         ("Synthetic Rama", "Synthetic Rame", "CONFIRMED"))
        self.assertEqual(saved["confirmed_from_translation_id"], revised.json()["id"])
        self.assertEqual(next(fact for fact in facts if fact["key"] == "citizenship_number")["review_status"], "PROPOSED")
        with main.Session() as db:
            references = profiles.confirmed_references(db, SimpleNamespace(
                person_id=UUID(person), document_id=UUID(next_source["id"]), payload={"pages": next_source["pages"]}))
        self.assertEqual(references, {"full_name": "Synthetic Rama"})
        self.alice.post(f"{profile}/facts/{name['fact_id']}/review",
                        json={"status": "CONFIRMED", "value": "Newer Synthetic Reading"}).raise_for_status()
        self.assertEqual(self.alice.post(confirm).status_code, 409)
        self.assertEqual(self.alice.get(f"/api/v1/translations/{base['id']}/download").status_code, 200)

    def test_full_edit_reads_positioned_and_inline_vml_textboxes(self):
        person, source = self.confirmed_document(category="land")
        word = Word()
        paragraph = word.add_paragraph()
        vml = "urn:schemas-microsoft-com:vml"
        word_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        for shape, style, box_style, label in [
            ("rect", "position:absolute;margin-left:1in;width:2in;height:1in;v-text-anchor:middle",
             "mso-fit-shape-to-text:false;v-text-anchor:middle", "Synthetic parcel"),
            ("oval", "width:60pt;height:28pt;v-text-anchor:middle",
             "v-text-anchor:middle", "Synthetic seal"),
            ("rect", "width:60pt;height:28pt;v-text-anchor:top",
             "v-text-anchor:middle", "Synthetic note"),
            ("rect", "position:absolute;left:180pt;top:140pt;width:200pt;height:26pt;"
                     "mso-position-horizontal-relative:page;mso-position-vertical-relative:page;",
             "v-text-anchor:top;mso-fit-shape-to-text:false", "Synthetic citizenship details"),
        ]:
            paragraph.add_run()._r.append(parse_xml(
                f'<w:pict xmlns:w="{word_ns}" xmlns:v="{vml}"><v:{shape} style="{style}">'
                f'<v:textbox style="{box_style}" inset="0,0,0,0"><w:txbxContent><w:p><w:r>'
                f'<w:rPr><w:highlight w:val="yellow"/></w:rPr><w:t>{label}</w:t>'
                f'</w:r></w:p></w:txbxContent></v:textbox></v:{shape}></w:pict>'
            ))
        stream = io.BytesIO()
        word.save(stream)
        upload = self.alice.post(f"/api/v1/documents/{source['id']}/corrected-translation",
                                 files={"file": ("synthetic.docx", stream.getvalue())})
        self.assertEqual(upload.status_code, 201, upload.text)
        download = f"/api/v1/translations/{upload.json()['id']}/download"
        original = self.alice.get(download)
        editable = self.alice.get(download, params={"for_edit": True})
        self.assertEqual(original.status_code, 200)
        self.assertEqual(editable.status_code, 200)
        self.assertEqual(self.bob.get(download, params={"for_edit": True}).status_code, 404)
        self.assertEqual(self.alice.get(download).content, original.content)
        with main.Session() as db:
            stored = db.get(Translation, UUID(upload.json()["id"]))
            raw = storage.path_for(stored.docx_storage_key).read_bytes()
        with ZipFile(io.BytesIO(raw)) as archive:
            saved = parse_xml(archive.read("word/document.xml"))
        with ZipFile(io.BytesIO(original.content)) as archive:
            before = parse_xml(archive.read("word/document.xml"))
        with ZipFile(io.BytesIO(editable.content)) as archive:
            after = parse_xml(archive.read("word/document.xml"))
        boxes_before = list(before.iter(f"{{{vml}}}textbox"))
        boxes_after = list(after.iter(f"{{{vml}}}textbox"))
        self.assertEqual([box.get("style") for box in boxes_after],
                         ["mso-fit-shape-to-text:false", None, "v-text-anchor:middle",
                          "mso-fit-shape-to-text:false"])
        saved_shape = list(saved.iter(f"{{{vml}}}textbox"))[-1].getparent()
        self.assertIn(";left:180pt;top:140pt;", saved_shape.get("style"))
        download_shape = boxes_before[-1].getparent()
        self.assertEqual(download_shape.get("style"),
                         "position:absolute;margin-left:180pt;margin-top:140pt;width:200pt;height:26pt;"
                         "mso-position-horizontal-relative:page;mso-position-vertical-relative:page;")
        self.assertEqual(boxes_before[-1].get("style"), "v-text-anchor:top;mso-fit-shape-to-text:false")
        self.assertEqual(boxes_after[-1].getparent().get("style"),
                         download_shape.get("style") + "v-text-anchor:top")
        namespaces = {"w": word_ns}
        for index, (original_box, editable_box) in enumerate(zip(boxes_before, boxes_after, strict=True)):
            if index < 3:
                self.assertEqual(editable_box.getparent().attrib, original_box.getparent().attrib)
            self.assertEqual(editable_box.get("inset"), original_box.get("inset"))
            self.assertEqual(editable_box.xpath(".//w:t/text()", namespaces=namespaces),
                             original_box.xpath(".//w:t/text()", namespaces=namespaces))
            self.assertEqual(editable_box.xpath(".//w:highlight/@w:val", namespaces=namespaces), ["yellow"])
        export = self.alice.post(f"/api/v1/people/{person}/export", json={})
        self.assertEqual(export.status_code, 202, export.text)
        worker.process(export.json()["id"])
        package = self.alice.get(f"/api/v1/jobs/{export.json()['id']}/download")
        self.assertEqual(package.status_code, 200, package.text)
        with ZipFile(io.BytesIO(package.content)) as archive:
            self.assertEqual(archive.read(archive.namelist()[0]), original.content)

    def test_highlight_preview_and_save_keep_other_highlights_and_compatibility_copy(self):
        _, source = self.confirmed_document()
        endpoint = f"/api/v1/documents/{source['id']}/corrected-translation"
        word = Word()
        word.add_paragraph("Synthetic form")
        content = """<w:txbxContent><w:p><w:r><w:t>Name: </w:t></w:r>
            <w:r><w:rPr><w:highlight w:val="yellow"/><w:b/></w:rPr><w:t>Synthetic</w:t></w:r>
            <w:r><w:rPr><w:highlight w:val="yellow"/></w:rPr>
            <w:t xml:space="preserve"> Example</w:t></w:r></w:p></w:txbxContent>"""
        word.add_paragraph().add_run()._r.append(parse_xml(f"""
            <mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
                xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
                xmlns:v="urn:schemas-microsoft-com:vml">
                <mc:Choice Requires="wps"><wps:txbx>{content}</wps:txbx></mc:Choice>
                <mc:Fallback><w:pict><v:rect><v:textbox>{content}</v:textbox></v:rect></w:pict></mc:Fallback>
            </mc:AlternateContent>"""))
        word.sections[0].footer.paragraphs[0].add_run("Synthetic footer").font.highlight_color = WD_COLOR_INDEX.YELLOW
        stream = io.BytesIO()
        word.save(stream)
        base = self.alice.post(endpoint, files={"file": ("draft.docx", stream.getvalue())}).json()
        review = f"/api/v1/translations/{base['id']}/highlights"
        marks = self.alice.get(review).json()
        self.assertEqual([mark["text"] for mark in marks], ["Synthetic Example", "Synthetic footer"])
        edits = {"edits": [{"id": marks[0]["id"], "text": "Confirmed Example", "confirmed": True}]}
        self.assertEqual(self.bob.get(review).status_code, 404)
        self.assertEqual(self.bob.post(review + "/preview", json=edits).status_code, 404)
        self.assertEqual(self.bob.post(review, json=edits).status_code, 404)
        self.assertEqual(self.alice.post(review, json={"edits": [edits["edits"][0]] * 2}).status_code, 422)
        with patch.object(worker, "render_word_pdf", return_value=b"%PDF-synthetic") as render:
            response = self.alice.post(review + "/preview", json=edits)
            self.assertEqual(response.headers["content-type"], "application/pdf")
            candidate = Word(io.BytesIO(render.call_args.args[0]))
            paragraphs = candidate.element.body.xpath(".//w:txbxContent/w:p")
            self.assertEqual(["".join(p.xpath(".//w:t/text()")) for p in paragraphs],
                             ["Name: Confirmed Example"] * 2)
            self.assertTrue(all(p.xpath(".//w:b") and not p.xpath(".//w:highlight") for p in paragraphs))
        self.assertEqual(self.alice.get(review).json(), marks)
        saved = self.alice.post(review, json=edits)
        self.assertEqual(saved.status_code, 201, saved.text)
        new_id = saved.json()["id"]
        self.assertEqual(self.alice.post(review, json=edits).json()["id"], new_id)
        remaining = self.alice.get(f"/api/v1/translations/{new_id}/highlights").json()
        self.assertEqual([mark["text"] for mark in remaining], ["Synthetic footer"])
        versions = f"/api/v1/documents/{source['id']}/translations"
        self.assertEqual(self.bob.get(versions).status_code, 404)
        newest = self.alice.get(versions).json()[0]
        self.assertEqual((newest["id"], newest["preview_pending"], newest["has_preview"]), (new_id, True, False))
        with main.Session() as db:
            jobs = db.scalars(select(Job).where(Job.document_id == UUID(source["id"]), Job.job_type == "preview"))
            preview_job = next(job.id for job in jobs if job.payload.get("translation_id") == new_id)
        with patch.object(worker, "render_word_pdf", return_value=b"%PDF-synthetic"):
            worker.process(str(preview_job))
        newest = self.alice.get(versions).json()[0]
        self.assertEqual((newest["id"], newest["preview_pending"], newest["has_preview"]), (new_id, False, True))

    def test_identification_keeps_pages_and_dispatch_recovers(self):
        from datetime import timedelta

        person = self.alice.post("/api/v1/people", json={"full_name": "Synthetic Workspace"}).json()["id"]
        uploads = []
        for label in ["FRONT", "BACK"]:
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((72, 72), label)
                data = pdf.tobytes()
            staged = self.alice.post(f"/api/v1/people/{person}/uploads", data={"defer": "true"},
                                     files={"files": (f"{label}.pdf", data, "application/pdf")})
            self.assertEqual(staged.status_code, 202)
            uploads.extend(staged.json()["uploads"])
        foreign = self.bob_workspace()
        self.assertEqual(self.bob.post(f"/api/v1/people/{foreign}/identify",
                                      json={"uploads": uploads}).status_code, 404)
        options = {"uploads": uploads, "auto": False}
        queued = self.alice.post(f"/api/v1/people/{person}/identify", json=options).json()["job_id"]
        repeated = self.alice.post(f"/api/v1/people/{person}/identify", json=options).json()["job_id"]
        self.assertEqual(repeated, queued)
        with patch.object(worker.process, "apply_async") as publish:
            worker.dispatch()
            worker.dispatch()
        publish.assert_called_once_with(args=[queued], queue="provider", retry=False)
        with patch.object(worker, "OpenAI") as provider:
            response = provider.return_value.__enter__.return_value.responses.parse
            response.return_value = SimpleNamespace(model="synthetic", usage=None, output_parsed=None)
            worker.process(queued)
        group = self.alice.get(f"/api/v1/people/{person}/documents").json()[0]
        self.assertEqual(group["grouping_status"], "REVIEW_REQUIRED")
        self.assertEqual(group["pages"], [[item, 1] for item in uploads])
        corrected = self.alice.post(f"/api/v1/people/{person}/group", json={"replaces": [group["id"]],
            "groups": [{"title": "Front and back", "pages": list(reversed(group["pages"]))}]})
        self.assertEqual(corrected.status_code, 200)
        self.assertEqual(self.alice.get(f"/api/v1/people/{person}/documents").json()[0]["revision"], 2)
        with main.Session.begin() as db:
            job = db.get(Job, UUID(queued))
            job.status = "RUNNING"
            job.heartbeat_at = now() - timedelta(minutes=8)
        worker.dispatch()
        self.assertEqual(self.alice.get(f"/api/v1/jobs/{queued}").json()["error_code"], "WORKER_INTERRUPTED")
