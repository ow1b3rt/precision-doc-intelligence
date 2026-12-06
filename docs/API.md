# API

The backend uses `/api/v1`. Authenticated clients can retrieve the OpenAPI JSON at `GET /api/v1/schema`. The login endpoint accepts a username and password and requires the configured Origin. Authenticated writes require the same Origin plus the `X-CSRF-Token` header populated from the `ndi_csrf` cookie.

People scope uploads, logical documents, versions, jobs and exports. Upload forms accept up to ten files in one request, with `single`, `auto`, `verify` and `reprocess` flags. The browser sends one file per request with `defer=true` so it can show individual progress, then queues identification for the ordered, authorized upload IDs. The grouping endpoint accepts ordered arrays of upload UUID and page-number pairs. Existing groups may be replaced only if the submitted groups account for all replaced pages. Translation and export operations return a job UUID. The jobs endpoint exposes state, stage and attempt count.

`POST /api/v1/people/{person_id}/confirm-grouping` accepts `documents`, a list of up to 100 objects with `id` and `revision`, and a `translation` mode. `auto` uses each group's saved automation preference, `always` explicitly queues translation with the group's verification setting, and `none` confirms without queuing. The response contains `documents` and `jobs` arrays of UUIDs. The request is atomic. Repeating confirmation at the same revision leaves already confirmed documents alone. A stale revision, archived group, or superseded group returns `409`.

`POST /api/v1/people/{person_id}/group` accepts `translation` set to `auto` by default or `none` for grouping only. Clients can send `expected_revisions` keyed by each replaced document UUID to reject stale edits. The response includes `jobs` for any translations queued by the edit.

Translation versions include `verification_method` when available. Values are `full`, `targeted` and `field_checks`. Usage records include `attempt_number`, `reasoning_tokens` and `processing_duration_ms` where available. These fields are nullable for historical records.

File routes return authorized bytes and support Range where backed by a FileResponse. SSE emits a snapshot of the signed-in user's notifications when it changes and periodically revalidates the session. List endpoints generally return the latest 100 results and support offsets where indicated by the schema.
