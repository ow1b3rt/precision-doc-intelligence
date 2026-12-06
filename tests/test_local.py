import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from openai import OpenAI
from PIL import Image
from pypdf import PdfReader, PdfWriter

import main


def make_docx(highlight=None, comments=False):
    doc = Document()
    run = doc.add_paragraph().add_run('English translation')
    run.font.highlight_color = highlight
    if comments:
        doc.add_comment(run, 'Review', author='Reviewer')
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def write_pdf(path):
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=100, height=100)
    writer.write(path)
    return path.read_bytes()


class LocalTests(unittest.TestCase):
    def test_docx(self):
        main.validate_docx(make_docx())

    def test_empty_docx(self):
        buffer = io.BytesIO()
        Document().save(buffer)
        with self.assertRaisesRegex(ValueError, 'editable body text'):
            main.validate_docx(buffer.getvalue())

    def test_invalid_docx(self):
        with self.assertRaisesRegex(ValueError, 'Invalid Word archive'):
            main.validate_docx(b'not a zip')

    def test_native_highlighting(self):
        main.validate_docx(make_docx(WD_COLOR_INDEX.YELLOW))
        with self.assertRaisesRegex(ValueError, 'must be yellow'):
            main.validate_docx(make_docx(WD_COLOR_INDEX.RED))
        with self.assertRaisesRegex(ValueError, 'comments'):
            main.validate_docx(make_docx(comments=True))

    def test_image(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'scan.png'
            Image.new('RGBA', (200, 300)).save(path)
            data, pages = main.prepare(path)
            self.assertTrue(data.startswith(b'%PDF'))
            self.assertEqual(pages, 1)

    def test_multipage_image(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'scan.tiff'
            image = Image.new('RGB', (20, 30))
            image.save(path, save_all=True, append_images=[image])
            data, pages = main.prepare(path)
            self.assertEqual(pages, 2)
            self.assertEqual(len(PdfReader(io.BytesIO(data)).pages), 2)

    def test_pdf_passthrough(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'scan.pdf'
            write_pdf(path)
            self.assertEqual(main.prepare(path), (path.read_bytes(), 2))

    def test_input_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'scan.pdf'
            with self.assertRaisesRegex(ValueError, 'does not exist'):
                main.prepare(path)
            path.write_bytes(b'%PDF-test')
            with self.assertRaisesRegex(ValueError, 'Unable to read PDF'):
                main.prepare(path)
            path.write_bytes(b'not a PDF')
            with self.assertRaisesRegex(ValueError, 'not a PDF'):
                main.prepare(path)
            with self.assertRaisesRegex(ValueError, 'Supported inputs'):
                main.prepare(path.with_suffix('.docx'))
            image_path = path.with_suffix('.png')
            Image.new('RGB', (20, 30)).save(image_path, format='JPEG')
            with self.assertRaisesRegex(ValueError, 'does not match'):
                main.prepare(image_path)
            write_pdf(path)
            with patch.object(main, 'MAX_PDF_BYTES', 20):
                with self.assertRaisesRegex(ValueError, 'smaller than'):
                    main.prepare(path)

    def test_atomic_save_and_temp_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'result.docx'
            main.save_docx(path, b'first', False)
            with self.assertRaises(FileExistsError):
                main.save_docx(path, b'second', False)
            self.assertEqual(path.read_bytes(), b'first')
            self.assertEqual(list(Path(folder).iterdir()), [path])
            main.save_docx(path, b'second', True)
            self.assertEqual(path.read_bytes(), b'second')

    def test_missing_key(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(main, 'ROOT', Path(folder)):
            (Path(folder) / '.env').write_text('OPENAI_API_KEY=\n')
            with patch.dict(os.environ, {}, clear=True), patch.object(main, 'OpenAI') as client:
                with self.assertRaisesRegex(ValueError, 'OPENAI_API_KEY'):
                    main.run(Namespace())
                client.assert_not_called()


class PipelineTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.enterContext(patch.object(main, 'ROOT', self.root))
        self.enterContext(patch.dict(os.environ, {'OPENAI_MODEL': main.DEFAULT_MODEL}, clear=True))
        (self.root / '.env').write_text(
            'OPENAI_API_KEY=offline-test-key\nOPENAI_MODEL=file-model\nVERIFY=true\nAPI_TIMEOUT=12\n'
        )
        prompts = self.root / 'prompts'
        prompts.mkdir()
        (prompts / 'system.md').write_text('System prompt')
        (prompts / 'verify.md').write_text('Verification prompt')
        source = self.root / 'scan.pdf'
        write_pdf(source)
        self.args = Namespace(source=source, output=None, model=None, verify=None,
                              overwrite=False, keep_remote=False)
        self.output = self.root / 'output' / 'scan_english.docx'
        self.draft = self.output.with_name('scan_english_draft.docx')
        self.requests = []
        self.responses = 0
        self.fail_review = False
        self.review_regions = None
        self.docx = make_docx(WD_COLOR_INDEX.YELLOW)
        self.logs = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.factory = self.enterContext(patch.object(main, 'OpenAI', side_effect=self.client))

    def client(self, **settings):
        return OpenAI(**settings, http_client=httpx.Client(transport=httpx.MockTransport(self.handle)))

    def handle(self, request):
        route = request.url.path
        self.requests.append((request.method, route))
        if request.method == 'DELETE':
            return httpx.Response(200, json={'deleted': True})
        if route == '/v1/files':
            self.assertIn(b'user_data', request.content)
            self.assertIn(b'%PDF', request.content)
            return httpx.Response(200, json={'id': 'file-source'})
        if route == '/v1/containers':
            self.assertEqual(json.loads(request.content)['file_ids'], ['file-source'])
            return httpx.Response(200, json={'id': 'cntr-test'})
        if route == '/v1/responses':
            self.responses += 1
            payload = json.loads(request.content)
            self.assertEqual(payload['model'], main.DEFAULT_MODEL)
            self.assertEqual(payload['tools'], [{'type': 'code_interpreter', 'container': 'cntr-test'}])
            self.assertFalse(payload['store'])
            self.assertNotIn('previous_response_id', payload)
            content = payload['input'][0]['content']
            if self.responses == 2 and self.review_regions:
                self.assertEqual(content[:-1], self.review_regions)
                self.assertNotIn('input_file', {item['type'] for item in content})
            else:
                self.assertEqual(content[0], {'type': 'input_file', 'file_id': 'file-source', 'detail': 'high'})
            if self.responses == 2:
                self.assertIn('Targeted prompt' if self.review_regions else 'Verification prompt', payload['instructions'])
                self.assertTrue(self.draft.exists())
                if self.fail_review:
                    return httpx.Response(500, json={'error': {'message': 'sensitive error body'}})
            annotations = [] if self.responses == 2 else [{
                'type': 'container_file_citation', 'container_id': 'cntr-test',
                'file_id': 'cfile-draft', 'filename': 'draft.docx', 'start_index': 0, 'end_index': 5,
            }]
            return httpx.Response(200, json={
                'model': main.DEFAULT_MODEL, 'status': 'completed',
                'output': [{'type': 'message', 'content': [{
                    'type': 'output_text', 'text': 'SENSITIVE MODEL TEXT', 'annotations': annotations,
                }]}],
                'usage': {'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15,
                          'input_tokens_details': {'cached_tokens': 2},
                          'output_tokens_details': {'reasoning_tokens': 3}},
            })
        if route == '/v1/containers/cntr-test/files':
            if request.url.params.get('after'):
                return httpx.Response(200, json={
                    'data': [{'id': 'cfile-final', 'path': '/mnt/data/final.docx'}], 'has_more': False,
                })
            return httpx.Response(200, json={
                'data': [{'id': 'cfile-draft', 'path': '/mnt/data/draft.docx'}], 'has_more': True,
                'last_id': 'cfile-draft',
            })
        if route.endswith('/content'):
            return httpx.Response(200, content=self.docx)
        self.fail(f'Unexpected route {route}')

    def test_v0(self):
        self.args.verify = False
        main.run(self.args)
        self.assertEqual(self.output.read_bytes(), self.docx)
        self.assertFalse(self.draft.exists())
        self.assertEqual(self.responses, 1)
        self.assertNotIn(('GET', '/v1/containers/cntr-test/files'), self.requests)
        self.assertIn('Estimated model token cost', self.logs.getvalue())
        self.assertNotIn('SENSITIVE MODEL TEXT', self.logs.getvalue())

    def test_v1(self):
        main.run(self.args)
        self.assertEqual(self.factory.call_args.kwargs['timeout'], 12)
        self.assertEqual(self.output.read_bytes(), self.docx)
        self.assertEqual(self.draft.read_bytes(), self.docx)
        self.assertEqual(self.responses, 2)
        self.assertEqual(self.requests.count(('GET', '/v1/containers/cntr-test/files')), 2)
        self.assertEqual(self.requests[-2:], [
            ('DELETE', '/v1/containers/cntr-test'), ('DELETE', '/v1/files/file-source'),
        ])

    def test_targeted_verification_uses_crops_without_reattaching_source(self):
        self.review_regions = [{'type': 'input_text', 'text': 'Source page 1'},
                               {'type': 'input_image', 'detail': 'high', 'image_url': 'data:image/jpeg;base64,eA=='}]
        records = []
        result = main.run(self.args, report_usage=lambda *record: records.append(record),
                          verification_plan=lambda *_: SimpleNamespace(regions=self.review_regions, instructions='Targeted prompt'))
        self.assertEqual(result['verification'], 'targeted')
        self.assertEqual([record[0] for record in records], ['translation', 'verification_regions'])
        self.assertEqual(records[1][2].output_tokens_details.reasoning_tokens, 3)
        self.assertEqual(self.output.read_bytes(), self.docx)

    def test_field_checks_skip_the_second_provider_request(self):
        result = main.run(self.args, verification_plan=lambda *_: SimpleNamespace(regions=[]))
        self.assertEqual(result['verification'], 'field_checks')
        self.assertEqual(self.responses, 1)
        self.assertEqual(self.output.read_bytes(), self.docx)

    def test_existing_draft_blocks_api(self):
        self.draft.parent.mkdir()
        self.draft.touch()
        with self.assertRaises(FileExistsError):
            main.run(self.args)
        self.factory.assert_not_called()

    def test_api_failure_preserves_draft_and_cleans_up(self):
        self.fail_review = True
        stdout = self.logs
        with patch('sys.argv', ['main.py', str(self.args.source)]):
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(main.main(), 1)
        self.assertEqual(self.responses, 2)
        self.assertIn('HTTP 500', stderr.getvalue())
        self.assertNotIn('sensitive error body', stderr.getvalue())
        self.assertIn('Verification failed', stdout.getvalue())
        self.assertTrue(self.draft.exists())
        self.assertFalse(self.output.exists())
        self.assertEqual(self.requests[-2:], [
            ('DELETE', '/v1/containers/cntr-test'), ('DELETE', '/v1/files/file-source'),
        ])

