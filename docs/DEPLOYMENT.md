# Deployment

Run the bundled Alembic upgrade before starting the version with student roles. The migration disables legacy operator accounts, revokes their sessions, and leaves their workspaces accessible to admins.

## Linux server with automatic HTTPS

Point your domain's DNS at the server and make inbound TCP ports 80 and 443 available to Caddy. Run from the repository root on the server:

```bash
cp -n .env.example .env
```

Edit `.env` and set `APP_ORIGIN=https://documents.example.com`, a random alphanumeric `POSTGRES_PASSWORD` of at least 24 characters, and a strong `ADMIN_PASSWORD` of at least 16 characters. Set `OPENAI_API_KEY` for live processing. Use `ADMIN_USERNAME` to override the default username `admin`. Single-quote values in `.env` when they contain dollar signs so Compose preserves them literally.

```bash
bash setup.sh
```

The script installs Docker Engine and Compose on Ubuntu or Debian if missing, applies migrations, provisions the administrator, starts the services, and waits for HTTPS readiness. Docker installation requires root or sudo. On other Linux distributions it uses an existing Docker Engine and Compose installation. Keep ports 80 and 443 free for this setup. DNS and any cloud firewall rules must be configured with your hosting provider.

### Shared server

Set `WEB_PORT=3085` or choose another unused port. The backend binds only to `127.0.0.1`. If your existing HTTPS proxy already uses ports 80 and 443, set `DEPLOY_PROXY=external` and keep `APP_ORIGIN` set to your public HTTPS domain. Route that domain through your existing proxy to `http://127.0.0.1:3085`. In this mode the installer checks the loopback backend. Your existing proxy is responsible for routing and TLS.

For private testing without a reverse proxy, set `DEPLOY_PROXY=local` and `APP_ORIGIN=http://localhost:3085` with the same port as `WEB_PORT`. Forward that port over SSH from your computer using `ssh -L 3085:127.0.0.1:3085 user@server`, then open `http://localhost:3085`.

For temporary direct IP testing, set `DEPLOY_PROXY=public-test`, `WEB_BIND=0.0.0.0`, `WEB_PORT=3069`, and `APP_ORIGIN=http://SERVER_IPV4:3069` in `.env`. Use your server's IPv4 address and rerun `bash setup.sh`. This publishes only the selected web port and leaves ports 80 and 443 alone. Allow inbound TCP on the selected port from your own IP in the hosting firewall. HTTP sends login credentials and document traffic without encryption. Use a disposable account and synthetic files for this mode.

Rerun the script after updating the checkout. It keeps application volumes and leaves the existing administrator password in place. After successful setup you can clear `ADMIN_PASSWORD` from `.env`. Use the interactive password-reset command to change the account later. Keep the original `POSTGRES_PASSWORD` for an initialized PostgreSQL volume.

Use `docker compose -f docker-compose.yml -f docker-compose.server.yml ps` and add `logs --tail=100 proxy api worker provider-worker` in place of `ps` to diagnose startup. Back up PostgreSQL and private storage before upgrades. If a migration fails, inspect it before attempting rollback or restoring the database snapshot.

## Local Compose setup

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
## Full DOCX editor

**Full edit** runs in the browser with assets served by the existing web app. Rebuild the web and API images as part of the normal deployment. The editor downloads and saves DOCX files through the authenticated versioned API. The API prepares an editor copy when older Word text boxes repeat their vertical alignment setting on the shape and textbox. Ordinary DOCX downloads use the stored file. Its WebAssembly font engine is allowed on the full-edit route. LibreOffice still generates saved PDF previews through the existing worker.
