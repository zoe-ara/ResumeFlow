# Troubleshooting

## Operational issues

### "JobVision session expired — landed on login page instead of..."

The collector detected a redirect to `account.jobvision.ir` or a `connect/authorize` URL instead of the expected page. This means the manually-established browser session has expired or was logged out. Reconnect via noVNC for that tenant and log in again manually; the next poll cycle will pick up automatically. No automatic re-authentication is attempted or possible — this is by design (see [SECURITY.md](SECURITY.md)).

### A resume stays in `awaiting_zobin` and never progresses

This means `CompanyWorkflow`/`SyncPlaywrightCompanyGateway.is_ready()` found the internal ticketing system's "create issue" form unavailable — almost always an expired login to that system in the shared Chromium session. Log in again via noVNC; the next cycle re-attempts delivery for that application without having consumed its single delivery attempt.

### e-estekhdam or Divar adapter logs "manual login required" / "no positions discovered" / "no conversations"

Same root cause as above, specific to that platform's session. These adapters detect a login form or CAPTCHA marker in the DOM and pause themselves for that cycle rather than guessing; re-authenticate via noVNC.

### Chromium fails to start after an abrupt container stop

`docker/entrypoint.sh` already removes stale `SingletonLock`/`SingletonSocket`/`SingletonCookie` files from the browser profile on every container start, specifically to avoid this. If Chromium still fails to start, check `docker compose logs <service>` for the `chromium` supervisor program's output — `supervisord.conf` restarts it automatically, but a corrupted profile directory under the `browser_data*` volume may need manual inspection.

### `docker compose up` fails because a volume or network doesn't exist

`docker-compose.yml` declares its volumes and network as `external: true` — Compose does not create them. See [DEPLOYMENT.md](DEPLOYMENT.md#external-docker-resources-must-exist-before-docker-compose-up) for the exact `docker volume create`/`docker network create` commands and expected names.

## Known dead or legacy artifacts

These exist in the repository but have no effect on runtime behavior. They are documented here so operators and future contributors don't spend time investigating them as bugs in the live data path.

| Artifact | Status | Detail |
|---|---|---|
| `config/selectors.yaml` / `SELECTORS_FILE` env var | **Dead.** Mounted by `docker-compose.yml` for all three collector services and set as an environment variable, but no Python code reads `SELECTORS_FILE`, and no file of that name is tracked in the repository (JobVision's DOM selectors come from the separate `RESUME_CARD_SELECTOR`/`RESUME_LINK_SELECTOR`/etc. variables instead). On some hosts this results in Docker silently creating an empty directory for the (non-existent) bind-mount source. Safe to leave as-is; has no effect on collection behavior. |
| `Dockerfile.collector` | **Orphaned duplicate** of the root `Dockerfile`, byte-for-byte identical. `docker-compose.yml`'s `build: .` always resolves to `Dockerfile`; `Dockerfile.collector` is not referenced anywhere. |
| `config/Dockerfile.webhook` | **Orphaned duplicate** of the root `Dockerfile.webhook`, byte-for-byte identical. Neither is referenced by `docker-compose.yml`; the webhook image is built manually (see [DEPLOYMENT.md](DEPLOYMENT.md#webhook-receiver-manual-deployment-not-part-of-docker-compose)). |
| `config/jobvision.example.json` | **Template only**, never loaded by any code. Exists purely so an operator can copy verified selector values into `.env` after inspecting the live, authenticated page. |
| `e_estekhdam_zobin_deliveries` table (`migrations/003_e_estekhdam_zobin_deliveries.sql`) | **Unused.** Created by that migration and redundantly re-created by `app/e_estekhdam.py`'s startup schema function, but no code anywhere reads or writes rows in it. Current e-estekhdam delivery idempotency uses the shared `company_workflow_deliveries` table instead (see [ARCHITECTURE.md](ARCHITECTURE.md#database-schema)). Do not expect this table to reflect delivery state. |
| `tests/test_e_estekhdam.py`, one assertion in `tests/test_company_workflow.py` | **Stale against current code** — see [TESTING.md](TESTING.md#known-gaps--verified-against-current-source) for exact details. `python -m pytest -q` is not currently green because of these. |
| `WEBHOOK_MAX_ATTEMPTS` | Parsed into settings but never compared against `resumes.webhook_attempts` anywhere in `app/`. The attempt counter increments on every webhook call; nothing currently caps retries at this value. |

## If you need to add a new tenant

1. Add a `collector-<name>` service to `docker-compose.yml`, copying the pattern of `collector-saba`/`collector-borna` (own `env_file`, own browser/resume volumes, own noVNC port).
2. Create the two new external volumes (`docker volume create <project>_browser_data_<name>` / `_resume_data_<name>`).
3. Create `.env.<name>` with a distinct `COMPANY_SLUG`, `NOVNC_PASSWORD`, and its own port mapping.
4. Add the tenant's resume volume (read-only) to the `panel` service's volumes, mounted at `/data/resumes/<name>`.
5. Add the tenant to `COMPANIES` in `panel/app.py` so the panel can route to it.
