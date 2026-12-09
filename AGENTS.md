# Nepali Document Intelligence

The CLI in `main.py` and its translation prompts define the current translation behavior. Keep the CLI backward compatible. Use native yellow Word highlighting as the sole uncertainty signal and a highlighted em dash for entirely unreadable text.

- `apps/api/app` owns authorization, persistence, upload validation, storage and worker orchestration.
- `apps/web` owns the Next.js presentation and browser interaction. It uses the same-origin versioned API.
- `scripts` owns local bootstrap provisioning. The HTTP API lets admins provision staff and consultancies provision student accounts.
- `prompts` contains translation, verification and grouping instructions.

Validate access through the user's role and student or document assignment on every resource request. Treat upload bytes and model output as untrusted. Keep credentials, document contents and raw provider errors out of logs and test fixtures. Persist frozen source pages before dispatching a translation.

Install dependencies with `python -m pip install -r apps/api/requirements.txt` and `npm ci` in `apps/web`. Run tests with `python -m unittest discover -s tests -v`, `npm run build` and `npx playwright test`. Use synthetic data and mock provider calls. Add schema changes through Alembic and verify the upgrade before merging.

A change is ready when its normal UI or CLI entry point works, access checks cover affected resources, tests pass and documentation matches verified behavior.
