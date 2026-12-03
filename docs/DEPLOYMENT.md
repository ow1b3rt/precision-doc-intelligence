# Deployment

From the repository root, preserve the existing `.env`. Add a long random alphanumeric `POSTGRES_PASSWORD`, keep or supply `OPENAI_API_KEY`, and set `APP_ORIGIN=http://localhost:3000` for local use.

```powershell
docker compose up -d --build
docker compose exec api alembic current
docker compose exec api python -m scripts.create_user --username admin --role admin
```

Open http://localhost:3000. The migration service runs automatically before the API and can be rerun with `docker compose run --rm migrate`. User scripts also support `list_users`, `reset_password --username NAME`, `disable_user --username NAME` and `revoke_sessions --username NAME`. Password entry is interactive and hidden.

The provider worker has its own queue and uses `OPENAI_CONCURRENCY`. Export and preview jobs use `WORKER_CONCURRENCY`. These settings are process limits per worker container. Keep a single provider worker replica to maintain the configured deployment-wide limit.

For HTTPS deployment, adapt `infrastructure/nginx/documents.conf` to the public host and TLS certificate paths. Set `APP_ORIGIN` to exactly the HTTPS origin. Keep the app bind on loopback and Redis, PostgreSQL and FastAPI on the private Compose network. The configured document size limit must fit within both proxy and API body budgets.

For backup, quiesce writes and workers, take a PostgreSQL dump and a private storage volume snapshot from the same maintenance window, and encrypt both before moving them off host. Restore to a separate deployment first. Apply Alembic, inspect the restored database, confirm each storage directory is present, then verify that a user can open an authorized synthetic artifact. Secure any copies and logs using the same access policy as the private volume.

`docker compose exec api python -m scripts.prune_storage` reports workspaces past `DELETED_PERSON_RETENTION_DAYS` and unreferenced artifacts older than 24 hours. Run it with `--apply` in a maintenance window to physically remove those records and artifacts. Workspaces with unfinished jobs are skipped during removal.
