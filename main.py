from __future__ import annotations

import argparse
import io
import logging
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, OpenAIError
from PIL import Image, ImageOps
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from date_rules import apply_ad_dates, calendar_instructions
from name_review import require_name_review

ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = 'gpt-6.2-astra'
API_URL = 'https://api.openai.com/v1'
MAX_PDF_BYTES = 50_000_000
IMAGE_FORMATS = {
    '.jpg': 'JPEG', '.jpeg': 'JPEG', '.png': 'PNG', '.webp': 'WEBP',
    '.tif': 'TIFF', '.tiff': 'TIFF',
}


def validate_docx(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.testzip() or 'word/document.xml' not in archive.namelist():
                raise ValueError('Invalid Word archive')
        doc = Document(io.BytesIO(data))
    except Exception as exc:
        raise ValueError('Invalid Word archive') from exc

    if not any(
        node.text and node.text.strip()
        for node in doc.element.body.xpath('.//w:p/w:r/w:t | .//w:p/w:hyperlink/w:r/w:t')
    ):
        raise ValueError('No editable body text found')

    for part in doc.part.package.parts:
        name = str(part.partname)
        if name.startswith('/word/comments'):
            raise ValueError('Word comments are not allowed')
        if name == '/word/document.xml' or name.startswith(('/word/header', '/word/footer')):
            for mark in part.element.xpath('.//w:highlight'):
                if mark.get(qn('w:val')) not in {'yellow', 'none'}:
                    raise ValueError('Word text highlighting must be yellow')


def prepare(path: Path) -> tuple[bytes, int]:
    suffix = path.suffix.lower()
    if suffix != '.pdf' and suffix not in IMAGE_FORMATS:
        raise ValueError('Supported inputs: PDF, JPG, PNG, WEBP, TIFF')
    if not path.is_file():
        raise ValueError(f'Input file does not exist: {path.name}')
    if suffix == '.pdf':
        with path.open('rb') as stream:
            pdf = stream.read(MAX_PDF_BYTES)
        if len(pdf) >= MAX_PDF_BYTES:
            raise ValueError('PDF must be smaller than 50 MB')
        if not pdf.startswith(b'%PDF-'):
            raise ValueError('Input is not a PDF')
        logging.getLogger('pypdf').setLevel(logging.CRITICAL)
        try:
            reader = PdfReader(io.BytesIO(pdf))
            if reader.is_encrypted:
                raise ValueError('Remove PDF password protection before processing')
            pages = len(reader.pages)
        except PyPdfError:
            raise ValueError('Unable to read PDF pages') from None
        if not pages:
            raise ValueError('PDF contains no pages')
        return pdf, pages

    try:
        with Image.open(path) as image:
            if image.format != IMAGE_FORMATS[suffix]:
                raise ValueError('Image content does not match its extension')
            frames = []
            for index in range(getattr(image, 'n_frames', 1)):
                image.seek(index)
                rgba = ImageOps.exif_transpose(image).convert('RGBA')
                page = Image.new('RGB', rgba.size, 'white')
                page.paste(rgba, mask=rgba.getchannel('A'))
                frames.append(page)
            buffer = io.BytesIO()
            frames[0].save(buffer, format='PDF', save_all=True, append_images=frames[1:],
                           resolution=150, quality=95)
    except (OSError, Image.DecompressionBombError):
        raise ValueError('Unable to read or convert the image') from None
    if buffer.tell() >= MAX_PDF_BYTES:
        raise ValueError('Converted PDF must be smaller than 50 MB')
    return buffer.getvalue(), len(frames)


def save_docx(path: Path, data: bytes, overwrite: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.docx-', dir=path.parent) as folder:
        pending = Path(folder) / 'document.tmp'
        pending.write_bytes(data)
        if overwrite:
            pending.replace(path)
        elif os.name == 'nt':
            pending.rename(path)
        else:
            os.link(pending, path)


def download(client, response, container: str, filename: str, *, limit=None) -> bytes:
    files = client.containers.files

    def retrieve(identifier):
        if limit is None:
            return files.content.retrieve(identifier, container_id=container).content
        with files.content.with_streaming_response.retrieve(identifier, container_id=container) as body:
            data = bytearray()
            for chunk in body.iter_bytes(chunk_size=16_384):
                if len(data) + len(chunk) > limit:
                    raise RuntimeError('Supplementary artifact exceeds its size limit')
                data.extend(chunk)
            return bytes(data)

    for item in response.output:
        if item.type != 'message':
            continue
        for content in item.content:
            if content.type != 'output_text':
                continue
            for citation in content.annotations:
                if (citation.type == 'container_file_citation'
                        and citation.container_id == container
                        and Path(citation.filename).name == filename):
                    return retrieve(citation.file_id)

    # SDK iteration follows all pages. Some responses omit the artifact citation.
    for file in files.list(container_id=container):
        if file.path == f'/mnt/data/{filename}':
            return retrieve(file.id)
    raise RuntimeError(f'Expected {filename} was not generated')


def token_cost(model, usage):
    # Standard synchronous rates in USD per million tokens, per OpenAI pricing.
    if model != DEFAULT_MODEL:
        return None
    rates = (8, 0.40, 40) if usage.input_tokens <= 272_000 else (16, 0.80, 60)
    cached = usage.input_tokens_details.cached_tokens
    return ((usage.input_tokens - cached) * rates[0] + cached * rates[1]
            + usage.output_tokens * rates[2]) / 1_000_000


def generate(client, model, source_id, container, prompt, task, filename, usages, *,
             report_usage=None, operation='translation', regions=None, extra_artifact=None):
    file_input = {'type': 'input_file', 'file_id': source_id}
    if model.startswith(('gpt-6', 'gpt-5.6')):
        file_input['detail'] = 'high'
    content = [file_input] if regions is None else regions
    started = time.monotonic()
    response = client.responses.create(
        model=model, instructions=prompt, store=False,
        input=[{'role': 'user', 'content': [*content, {'type': 'input_text', 'text': task}]}],
        tools=[{'type': 'code_interpreter', 'container': container}], tool_choice='required',
        service_tier='default',
    )
    usages.append((response.model or model, response.usage))
    if report_usage is not None:
        report_usage(operation, response.model or model, response.usage, time.monotonic() - started)
    if response.status != 'completed':
        raise RuntimeError('OpenAI response did not complete')
    data = download(client, response, container, filename)
    validate_docx(data)
    if extra_artifact is not None:
        name, receive = extra_artifact
        try:
            artifact = download(client.with_options(timeout=30, max_retries=0), response, container, name, limit=256_000)
        except (OpenAIError, RuntimeError):
            artifact = None
        receive(artifact)
    return data


def report(usages, started, verification, output):
    for model, usage in usages:
        if usage is None:
            print(f'Response model {model} | Token usage unavailable')
        else:
            print(f'Response model {model} | Input tokens {usage.input_tokens} | '
                  f'Output tokens {usage.output_tokens} | Total tokens {usage.total_tokens}')
    if usages:
        estimates = [token_cost(model, usage) if usage else None for model, usage in usages]
        if all(cost is not None for cost in estimates):
            print(f'Estimated model token cost USD ${sum(estimates):.6f} | '
                  'Code Interpreter container charges billed separately')
        else:
            print('Model token cost estimate unavailable | Container charges billed separately')
    else:
        print('Token usage unavailable')
    print(f'Duration {time.monotonic() - started:.1f}s | Verification {verification} | '
          f'Final output {output or "not written"}')


def run(args, *, progress=None, system_prompt=None, verification_model=None, report_usage=None,
        verification_plan=None, draft_artifact=None, review_context=None):
    cli = progress is None
    if cli:
        load_dotenv(ROOT / '.env', override=False)
        progress = lambda stage: None
    key = os.getenv('OPENAI_API_KEY', '').strip()
    if not key:
        raise ValueError('Set OPENAI_API_KEY in .env or the process environment')
    model = (args.model or os.getenv('OPENAI_MODEL', '')).strip() or DEFAULT_MODEL
    verify = args.verify if args.verify is not None else os.getenv('VERIFY', '').strip().lower() in {
        'true', '1', 'yes', 'on',
    }
    try:
        timeout = int(os.getenv('API_TIMEOUT', '900'))
        if timeout <= 0:
            raise ValueError
    except ValueError:
        raise ValueError('API_TIMEOUT must be a positive integer in seconds') from None

    source = args.source.resolve()
    output = (args.output or ROOT / 'output' / f'{source.stem}_english.docx').resolve()
    draft = output.with_name(f'{output.stem}_draft.docx')
    for target in (output, draft) if verify else (output,):
        if target.suffix.lower() != '.docx' or target.resolve() == source:
            raise ValueError('Output must be a separate .docx file')
        if target.exists() and not args.overwrite:
            raise FileExistsError(f'{target} already exists; use --overwrite')

    started = time.monotonic()
    pdf, pages = prepare(source)
    calendar_rule = calendar_instructions()
    prompt = (system_prompt or (ROOT / 'prompts/system.md').read_text(encoding='utf-8')) + '\n\n' + calendar_rule
    review = (ROOT / 'prompts/verify.md').read_text(encoding='utf-8') if verify else ''
    if cli:
        print(f'Model {model} | Input {source.name} | Pages {pages}', flush=True)
    file_id = container = saved = None
    usages = []
    verification = 'pending' if verify else 'disabled'
    # SDK debug diagnostics may include request or response payloads.
    logging.getLogger('openai').setLevel(logging.CRITICAL)
    with OpenAI(api_key=key, base_url=API_URL, timeout=timeout, max_retries=0) as client:
        try:
            progress('uploading')
            file_id = client.files.create(
                purpose='user_data', file=('source.pdf', pdf, 'application/pdf')
            ).id
            container = client.containers.create(
                name='nepali-document-translation', file_ids=[file_id]
            ).id
            progress('translating')
            task = 'Translate the attached source. Save /mnt/data/draft.docx.'
            draft_prompt, extra_artifact = prompt, None
            if draft_artifact is not None:
                name, instructions, receive = draft_artifact
                task += f' Also save /mnt/data/{name} as requested in the instructions.'
                draft_prompt += '\n\n' + instructions
                extra_artifact = (name, receive)
            data = generate(
                client, model, file_id, container, draft_prompt,
                task, 'draft.docx', usages, report_usage=report_usage, extra_artifact=extra_artifact,
            )
            if verify:
                save_docx(draft, require_name_review(apply_ad_dates(data)), args.overwrite)
                if cli:
                    print(f'Draft saved at {draft}', flush=True)
                verification = 'failed'
                progress('verifying')
                context = review_context() if review_context is not None else ''
                plan = verification_plan(source, data) if not context and verification_plan is not None else None
                if plan is None:
                    task = 'Review /mnt/data/draft.docx against the attached original. Save /mnt/data/final.docx.'
                    if context:
                        task += '\n\n' + context
                    data = generate(
                        client, verification_model or model, file_id, container, prompt + '\n\n' + review,
                        task, 'final.docx', usages, report_usage=report_usage,
                        operation='verification',
                    )
                    review_outcome = 'completed'
                elif plan.regions:
                    data = generate(
                        client, verification_model or model, file_id, container, plan.instructions + '\n\n' + calendar_rule,
                        'Review the attached regions against /mnt/data/draft.docx. '
                        'Save /mnt/data/final.docx.', 'final.docx', usages, report_usage=report_usage,
                        operation='verification_regions', regions=plan.regions,
                    )
                    review_outcome = 'targeted'
                else:
                    review_outcome = 'field_checks'
            save_docx(output, require_name_review(apply_ad_dates(data)), args.overwrite)
            saved = output
            if verify:
                verification = review_outcome
        finally:
            if not args.keep_remote:
                cleanup = client.with_options(timeout=30, max_retries=2)
                for label, resource, identifier in (
                    ('container', cleanup.containers, container),
                    ('source file', cleanup.files, file_id),
                ):
                    if identifier:
                        try:
                            resource.delete(identifier)
                        except APIStatusError as exc:
                            if exc.status_code != 404:
                                print(f'Cleanup failed for {label} (HTTP {exc.status_code})',
                                      file=sys.stderr)
                        except OpenAIError:
                            print(f'Cleanup failed for {label}', file=sys.stderr)
            else:
                print(f'Remote IDs retained: file={file_id}, container={container}', file=sys.stderr)
            if cli:
                report(usages, started, verification, saved)
    return {'output': saved, 'usage': usages, 'verification': verification,
            'duration': time.monotonic() - started, 'model': model}


def main():
    parser = argparse.ArgumentParser(
        description='Translate Nepali official documents into editable English Word files'
    )
    parser.add_argument('source', type=Path)
    parser.add_argument('-o', '--output', type=Path)
    parser.add_argument('--model')
    parser.add_argument('--verify', action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument('--overwrite', action='store_true')
    parser.add_argument('--keep-remote', action='store_true', help='Retain remote resources for debugging')
    try:
        run(parser.parse_args())
    except APITimeoutError:
        print('Error: OpenAI request timed out. Check API_TIMEOUT and output files.', file=sys.stderr)
    except APIConnectionError:
        print('Error: Unable to connect to the OpenAI API.', file=sys.stderr)
    except APIStatusError as exc:
        print(f'Error: OpenAI HTTP {exc.status_code}. Check API credentials, model access, '
              'billing, and rate limits.', file=sys.stderr)
    except OpenAIError:
        print('Error: OpenAI SDK request failed.', file=sys.stderr)
    except OSError as exc:
        print(f'Error: Local file operation failed ({type(exc).__name__}). '
              'Check output paths, permissions, and --overwrite.', file=sys.stderr)
    except (ValueError, RuntimeError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
