# Testing

```powershell
.\.venv\Scripts\python.exe -m pip install -r apps/api/requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
cd apps/web
npm.cmd ci
npm.cmd run build
npx.cmd playwright install chromium
npx.cmd playwright test
```

The CLI tests use mocked provider HTTP calls. Web integration tests default to a temporary SQLite schema and accept `NDI_TEST_POSTGRES_URL` to run against temporary schemas created and removed in a development PostgreSQL database. They simulate Redis login throttling and use synthetic originals and stubbed provider and converter outputs. They exercise the actual FastAPI endpoints and Celery task implementation in process. Playwright uses a built Next.js server and intercepts API calls with synthetic responses.

Ordinary tests require no provider key and make no paid API calls. To run the explicit live smoke test once using an approved source, set `NDI_RUN_LIVE=1` and `NDI_LIVE_DOCUMENT` to its path, then run `python -m unittest discover -s tests -p test_live.py -v`. The test asks the existing CLI for one paid translation without verification and validates its temporary DOCX.

## Comparing models and verification modes

Keep an approved labeled corpus outside the repository. Use clean printed PDFs, scans, handwritten records, dense tables, and mixed uploads that span a grouping batch boundary. A translation manifest contains a `cases` array. Each case has `source` (relative to the manifest) and at least one of `fields`, `required_text`, and `highlighted`. The following is synthetic.

```json
{"cases":[{"source":"sample.pdf","fields":["Certificate Number: 000712"],"required_text":["Synthetic certificate"],"highlighted":["—"]}]}
```

Run the same manifest with the same verification mode for each model. `--live` uses the configured API key and sends the approved documents for paid processing. The report shows aggregate exact-field checks, required text, expected native yellow highlighting, tokens, acceptance against those checks, and median latency. Optional `--rates` and `--container-cost` produce an estimated cost per accepted document from short-context usage. Rates are a JSON mapping from returned model IDs to arrays of uncached input, cached input and output USD per million tokens. Human review is needed to score layout fidelity, omissions outside the labeled fields, and unwarranted highlights.

```powershell
.\.venv\Scripts\python.exe -m scripts.compare_translations path\to\manifest.json --live --model gpt-6.2-astra --model gpt-6.2-sol --verification full
```

For grouping, compare the same ordered mixed uploads with `SEGMENTATION_DETAIL=high` and `low`, then compare `SEGMENTATION_MODEL=gpt-6.1-terra` with Astra. Keep `SEGMENTATION_REVIEW_MODEL=gpt-6.2-astra` for high-detail follow-ups when testing Terra. Score exact ordered groups and whether ambiguous boundaries were routed to review. Compare aggregate usage for all related attempts before changing model defaults. To compare regional and full verification, repeat the translation benchmark with `--verification targeted` and compare the same checks.
