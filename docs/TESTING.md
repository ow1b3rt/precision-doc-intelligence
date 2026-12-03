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
