import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pymupdf
from docx import Document as Word
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.pool import StaticPool

from apps.api.app import main, quality, security, storage, worker
from apps.api.app.db import Base, Document, Job, SourcePage, Translation, User, now
from apps.api.app.security import ORIGIN, passwords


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
            session.add_all(User(username=name, display_name=name, role="operator", password_hash=self.hash)
                            for name in ("alice", "bob"))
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
        word.save(stream)
        self.assertEqual(self.alice.post(f"/api/v1/documents/{document_id}/corrected-translation",
                          files={"file": ("corrected.docx", stream.getvalue())}).json()["version"], 2)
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
        foreign = self.bob.post("/api/v1/people", json={"full_name": "Other Workspace"}).json()["id"]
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
