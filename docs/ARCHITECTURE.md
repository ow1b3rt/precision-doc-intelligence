# Architecture

Next.js serves the UI and forwards versioned API calls to FastAPI using the same origin. FastAPI uses SQLAlchemy and a private volume. A dedicated dispatcher polls committed PostgreSQL job rows and publishes task IDs to Redis. Celery workers claim those rows before processing and use the same private volume as the API.

```mermaid
flowchart LR
    Browser --> Web[Next.js]
    Web --> API[FastAPI]
    API --> DB[(PostgreSQL)]
    API --> Volume[(Private storage)]
    Dispatch[Dispatcher] --> DB
    Dispatch --> Redis[(Redis)]
    Redis --> Worker[Celery worker]
    Worker --> DB
    Worker --> Volume
    Worker --> Provider[OpenAI]
    Worker --> Convert[LibreOffice]
```

Jobs carry a frozen ordered source list. The worker locks job rows when claiming and finalizing. The dispatcher republishes waiting jobs that have not been claimed after three minutes. Stalled running jobs fail with an interrupted state so an operator can determine whether to retry a request that may have reached OpenAI. A duplicate broker delivery does not acquire an already running or completed job.

Profile extraction runs on the provider queue and records reviewable facts against the job's frozen source pages. Layout templates belong to the workspace owner and hold format geometry and editable Word structure. The worker matches them against frozen source pages. Any explicit API template selection is frozen in the job payload. See [knowledge base and layouts](KNOWLEDGE_BASE.md).
