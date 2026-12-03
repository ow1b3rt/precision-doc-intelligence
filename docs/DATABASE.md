# Database

PostgreSQL is the deployment database. The initial Alembic revision creates UUID identifiers, foreign keys, unique usernames, unique session-token hashes, per-person SHA-256 uniqueness and unique translation version numbers. UTC timestamps are written by the API and worker. The web UI formats them for Asia/Kathmandu.

Apply migrations with `docker compose run --rm migrate`. Check migration status with `docker compose exec api alembic current`. For schema changes, update the SQLAlchemy models, generate an Alembic revision against a migrated development database, inspect the revision, and run upgrade and downgrade tests. Source snapshots on jobs and versions intentionally retain ordered upload IDs and page numbers independently of the current grouping.

Person deletion hides the workspace and associated authorized endpoints. The administrative retention command can purge expired workspaces and orphaned artifacts.
