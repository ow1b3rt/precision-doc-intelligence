import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pymupdf
from docx import Document as Word
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from apps.api.app import main, security, storage, worker
from apps.api.app.db import Base, Job, User, now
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
            return {"usage": [("synthetic", SimpleNamespace(input_tokens=10, output_tokens=5,
                    input_tokens_details=SimpleNamespace(cached_tokens=0)))]}
        def fake_preview(source):
            key, target = storage.allocate("previews")
            target.write_bytes(data)
            return key
        with patch.object(worker.engine, "run", mocked_translation), patch.object(worker, "preview", fake_preview):
            worker.process(queued.json()["id"])
        versions = self.alice.get(f"/api/v1/documents/{document_id}/translations").json()
        self.assertEqual(len(versions), 1, self.alice.get(f"/api/v1/jobs/{queued.json()['id']}").text)
        translation = versions[0]["id"]
        self.assertEqual(self.bob.get(f"/api/v1/translations/{translation}/preview").status_code, 404)
        self.assertEqual(self.bob.get(f"/api/v1/translations/{translation}/download").status_code, 404)
        self.assertTrue(self.alice.get(f"/api/v1/translations/{translation}/download").content.startswith(b"PK"))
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
