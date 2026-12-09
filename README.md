# Precision Document Intelligence

## Web application

For a Linux server, edit `.env` and run `bash setup.sh`. The script sets up Compose, migrations, the first administrator, and automatic HTTPS for your domain. [Linux server setup](docs/DEPLOYMENT.md#linux-server-with-automatic-https)

The private web application provides student workspaces, original uploads, grouping review, background translation, Word versions, previews and ZIP exports. Preserve the existing `.env` and add a random alphanumeric `POSTGRES_PASSWORD`. Set `OPENAI_API_KEY` for live translation and automatic document identification.

Admins create consultancy, translator, and reviewer accounts in **Accounts**. A consultancy creates a student and sets the initial login in **Students**. The student and consultancy can both upload documents, track progress, and download approved Word files. Account holders can change their password in **Settings**.

The assigned translator checks the grouping, starts translation, edits the draft, and submits it for review. The assigned reviewer approves the translation or returns it with notes. Admins can find work awaiting assignment in the **Students** filters, reassign the translator or reviewer, and approve translations directly. On narrow screens, use the navigation menu beside the application name to switch sections.

In Document review, use **Compare** to view the source and translation together, or select a full-width view for either document. **Open PDF** opens all pages in a separate browser tab.

```powershell
docker compose up -d --build
docker compose exec api alembic current
docker compose exec api python -m scripts.create_user --username admin --role admin
```

Open http://localhost:3000. See [deployment](docs/DEPLOYMENT.md), [architecture](docs/ARCHITECTURE.md), [testing](docs/TESTING.md) and [implementation status](docs/IMPLEMENTATION_STATUS.md).

## Command-line workflow

Translate official Nepali documents into editable English Word files. The original PDF and translation instructions go to a multimodal OpenAI model, which generates the DOCX using Code Interpreter. V1 makes a fresh request to compare the draft with the source and keeps both Word files.

## Windows setup

Use Python 3.13. Run these commands from the project directory in PowerShell.

```powershell
py -0p
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip setuptools wheel
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
notepad .env
```

Set `OPENAI_API_KEY` to an OpenAI API project key. API billing is separate from a ChatGPT subscription. Process environment variables take precedence over `.env`. The virtual environment executable works without activating PowerShell scripts.

| Setting | Default | Purpose |
| --- | --- | --- |
| `OPENAI_API_KEY` | Required | OpenAI API project key |
| `OPENAI_MODEL` | `gpt-6.2-astra` | Documented PDF and Code Interpreter support. Your API project needs access. |
| `VERIFY` | `false` | Enable V1 by default. The CLI flags `--verify` and `--no-verify` override it. |
| `API_TIMEOUT` | `900` | SDK timeout in seconds for upload, generation, and download requests. |

Set `OPENAI_MODEL` or use `--model MODEL` to select an accessible Responses API model with vision, PDF inputs, and Code Interpreter support. The OpenAI model list shows IDs available to your project. Check those IDs against the model documentation for tool support.

## Run a document

Place an authorized scan at `input\document.pdf`, or substitute its actual filename.

```powershell
.\.venv\Scripts\python.exe main.py input\document.pdf
.\.venv\Scripts\python.exe main.py input\document.pdf --verify --overwrite
```

Inputs are PDF, JPG/JPEG, PNG, WebP, and TIFF. Images are wrapped in a PDF locally, preserving multiple frames where present. PDFs must be readable, unencrypted, and under 50 MB after conversion. PDF input gives the model page images and any extractable text.

The default final path is `output\document_english.docx`. V1 also saves `output\document_english_draft.docx`, including when the second pass fails. Set a custom final path with `-o path.docx`. Existing files require `--overwrite`.

The prompts in `prompts/` cover printed and handwritten text, page structure, date transcription, and placeholders for non-text elements. Complete, legible Bikram Sambat dates are rendered as locally computed Gregorian A.D. dates in the delivered Word document. Unreadable text and B.S. dates without a reliable A.D. conversion display a native yellow-highlighted em dash. The local validator checks the Word archive, editable body text, highlight colors, and Word comments. Compare the result with the source before official use.

## Troubleshooting

- A missing key stops the command before upload. Check the key and the API project's access and billing if you receive HTTP 401, 403, or 404.
- For HTTP 429, check project quota and rate limits. Paid requests are not retried automatically. If a generation times out, the server may already have started work. Review the local draft and API usage before rerunning.
- If the file is too large, split or rescan it. If Word is holding the destination open, close the document before overwriting it.
- The client tries to remove the uploaded source and its container even when a run fails. Cleanup uses bounded retries. The debug flag `--keep-remote` leaves these resources in your OpenAI project.
- Each run that reaches the API reports the requested model, input filename, page count, elapsed time, verification status, and final path. It prints API token counts per response when available. For the documented default model, the token estimate uses Standard rates and excludes container charges.

## Offline tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Tests use temporary documents and mock OpenAI HTTP requests. A successful live run is required to verify account access and actual document generation quality.

## Data handling

Documents go to the OpenAI API with `store=false` on Responses requests. This setting and the client's cleanup do not guarantee zero retention. Local scans, drafts, outputs, and logs can contain personal information. Keep them private and avoid committing them or `.env`.

## OpenAI references

- [File inputs](https://developers.openai.com/api/docs/guides/file-inputs)
- [Code Interpreter](https://developers.openai.com/api/docs/guides/tools-code-interpreter)
- [Container file download](https://developers.openai.com/api/reference/python/resources/containers/subresources/files/subresources/content/methods/retrieve)
- [GPT-6.2 Astra](https://developers.openai.com/api/docs/models/gpt-6.2-astra)
- [API pricing](https://developers.openai.com/api/docs/pricing)
