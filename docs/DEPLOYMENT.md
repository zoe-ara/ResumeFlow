# Deployment

This describes what the committed configuration actually does. It does not claim the stack has been built or run successfully in this environment — see [VALIDATION.md](../VALIDATION.md) for what was and was not verified on the packaging host.

## Prerequisites

- A Linux host with Docker and Docker Compose.
- Outbound network access to JobVision, e-estekhdam.com, and/or Divar.ir, depending on which adapters are enabled.
- An Ollama instance (or another OpenAI-compatible endpoint) reachable from the containers, if AI-assisted classification/filtering is enabled. The default `AI_BASE_URL`/`E_ESTEKHDAM_OLLAMA_URL` (`http://host.docker.internal:11434`) assumes Ollama runs on the Docker host itself.
- Network/VNC access restricted to a trusted LAN or VPN — see [SECURITY.md](SECURITY.md) for why this matters; the collector and panel ports are plain HTTP.

## External Docker resources (must exist before `docker compose up`)

`docker-compose.yml` declares its named volumes and network as `external: true`, meaning Docker Compose will **not** create them automatically; the host administrator must create them first, under the exact names Compose expects (`<project>_<name>`, where `<project>` defaults to the directory name `docker-ubuntu-novnc-ssh-tunnel-postgresql`):

```bash
docker network create docker-ubuntu-novnc-ssh-tunnel-postgresql_backend
docker volume create docker-ubuntu-novnc-ssh-tunnel-postgresql_browser_data
docker volume create docker-ubuntu-novnc-ssh-tunnel-postgresql_resume_data
docker volume create docker-ubuntu-novnc-ssh-tunnel-postgresql_browser_data_saba
docker volume create docker-ubuntu-novnc-ssh-tunnel-postgresql_resume_data_saba
docker volume create docker-ubuntu-novnc-ssh-tunnel-postgresql_browser_data_borna
docker volume create docker-ubuntu-novnc-ssh-tunnel-postgresql_resume_data_borna
```

(`postgres_data` is the one volume Compose manages itself.) If the project directory is renamed, or `docker compose -p <name>` is used, these names must be created to match.

## Environment files

Each tenant container reads its own env file:

| Service | `env_file` |
|---|---|
| `collector` | `.env` |
| `collector-saba` | `.env.saba` |
| `collector-borna` | `.env.borna` |
| `panel` | `.env` |

Start from `.env.example` for each file; it documents every variable with inline comments. Per-tenant files additionally need a distinct `COMPANY_SLUG`, `NOVNC_PASSWORD`, and browser-profile isolation (handled automatically by the separate volumes in `docker-compose.yml`). Full variable reference: [CONFIGURATION.md](CONFIGURATION.md).

All three collector tenants and the panel share one `DATABASE_URL` — one PostgreSQL instance, one `db` service.

## Bringing up the stack

```bash
docker compose build
docker compose up -d db
docker compose up -d collector collector-saba collector-borna panel
```

The `db` service must report healthy (via its `pg_isready` healthcheck) before the collector/panel containers start; `docker-compose.yml` encodes this with `depends_on: condition: service_healthy`.

## Applying database migrations

There is no migration runner. `app/db.py` applies a small set of additive `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` statements automatically on every collector startup (safe to run repeatedly), but the numbered files under `migrations/` are **not** applied automatically and must be run manually, once, in order:

```bash
docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < migrations/003_e_estekhdam_zobin_deliveries.sql
docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < migrations/004_company_workflow_deliveries.sql
docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < migrations/005_e_estekhdam_delivery_key.sql
```

(`003` creates a table that is no longer used by any current code path; see [ARCHITECTURE.md](ARCHITECTURE.md#database-schema). It is still required to run `003` before `004`/`005` on a fresh database only if you intend to keep migration history linear — on a new deployment it is simplest to apply all three in order regardless.)

## First-run manual login (every tenant)

The collector never authenticates itself. For each tenant:

1. Open `http://<LAN_BIND_IP>:<port>` (`6080` for `main`, `6081` for `saba`, `6082` for `borna`) in a browser and connect via noVNC using that tenant's `NOVNC_PASSWORD`.
2. Inside the embedded Chromium, manually log in to whichever platforms that tenant's adapters are enabled for (JobVision, e-estekhdam.com, Divar.ir).
3. Leave the session open. The collector reuses this authenticated browser context indefinitely; it will log a warning and pause the affected adapter if the session expires, rather than attempting to re-authenticate.

## Enabling optional features

Every integration beyond basic JobVision collection and local classification is off by default. Enabling delivery, webhooks, or auto-reply requires deliberately setting the relevant flags described in [CONFIGURATION.md](CONFIGURATION.md) — most features have at least two independent gates (an "enabled" flag and a separate "send/auto" flag) plus, for first production use, a single-application test allowlist.

## Webhook receiver (manual deployment, not part of Docker Compose)

`webhook_receiver.py` is a reference implementation of the internal HR-side receiver; it is not started by `docker-compose.yml`. It is built from the already-built collector image and run separately:

```bash
docker build -f Dockerfile.webhook -t resumeflow-webhook .
docker run -d --name resumeflow-webhook \
  -e WEBHOOK_SECRET=<same value as the collector's WEBHOOK_SECRET> \
  -p 127.0.0.1:8081:8081 \
  -v webhook_events:/data/events \
  resumeflow-webhook
```

`Dockerfile.webhook`'s `FROM` line expects an image literally named `docker-ubuntu-novnc-ssh-tunnel-postgresql-collector:latest` to already exist locally (i.e., build the collector first). `config/Dockerfile.webhook` is an identical, unreferenced duplicate of the root `Dockerfile.webhook`.

## Standalone tools

Neither tool below is containerized or started by Docker Compose. Both assume a Chromium instance reachable at `BROWSER_CDP_URL` (default `http://127.0.0.1:9222`) with an already-authenticated session for the relevant platform — in practice, run on the same host as a collector container, or against its exposed CDP port.

**`jobinja_standalone/`** — operator-run CLI for a small, pre-approved batch of Jobinja.ir postings (bounded to exactly 5 approved job IDs by `jobinja_prepare.py`). Copy `jobinja_standalone/.env.example` to `jobinja_standalone/jobinja.env` and populate `verified_jobs.json` before running. `ZOBIN_SEND_ENABLED` and `ZOBIN_REAL_SUBMISSION_APPROVED` must both be explicitly set to submit anything; `jobinja_prepare.py` itself refuses to run unless both are still `false` (it is a preparation-only step).

**`monthly_bonus/run.py`** — intended to run on a schedule (e.g., cron) on the Docker host. It uses `docker exec` against a container literally named `docker-ubuntu-novnc-ssh-tunnel-postgresql-collector-1` (the default Compose container name for the `main` tenant's `collector` service), so it must run on the same host as that container and after it has been started at least once under that name. It uses a `run.lock` file to prevent overlapping runs, and reads its internal ticketing endpoint/parent-issue identifiers from `MONTHLY_BONUS_BASE_URL`, `MONTHLY_BONUS_PARENT_KEY`, and `MONTHLY_BONUS_PARENT_ID` at invocation time — these must be present in whatever environment invokes the script (e.g., the cron job's environment), not only in `.env`.
