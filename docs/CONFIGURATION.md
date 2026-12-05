# Configuration reference

All variables are read from process environment / `.env` files; none are hardcoded in source beyond the defaults shown. Variables marked **gate** default closed (`false`/empty) and must be deliberately opened before the corresponding external write action (ticketing delivery, webhook call, chat reply) can occur.

## Core / database

| Variable | Default | Used by | Notes |
|---|---|---|---|
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | — | `db` service | Required; no default password. |
| `DATABASE_URL` | — | collector, panel | SQLAlchemy `postgresql+psycopg://` URL; panel strips the `+psycopg` suffix itself. |
| `NOVNC_PASSWORD` | — | `docker/entrypoint.sh` | Required at container start; entrypoint exits if unset. |
| `LAN_BIND_IP` | — | `docker-compose.yml` | Host/interface IP that noVNC and panel ports bind to. Required by Compose's `?set ...` syntax. |
| `TZ` | — | all containers | Container timezone. |
| `COMPANY_SLUG` | `main` | collector, e-estekhdam, Divar adapters | Tenant tag written to every row this container produces. |
| `LOG_LEVEL` | `INFO` | collector | Standard Python logging level name. |

## Collector / JobVision (`app/settings.py`)

| Variable | Default | Notes |
|---|---|---|
| `BROWSER_CDP_URL` | `http://127.0.0.1:9222` | Chrome DevTools Protocol endpoint of the already-running, already-authenticated Chromium. |
| `JOBVISION_INBOX_URL` | `https://jobvision.ir/employer` | Used only by the DOM-scraping fallback path. |
| `RESUME_CARD_SELECTOR` | `[data-resume-id]` | DOM fallback only. |
| `RESUME_LINK_SELECTOR` | `a[href*="resume"]` | DOM fallback only. |
| `DOWNLOAD_SELECTOR` | `a[href*="download"], button:has-text("دانلود")` | DOM fallback only. |
| `NEXT_PAGE_SELECTOR` | empty | DOM fallback only; empty disables pagination. |
| `POLL_INTERVAL_SECONDS` | `300` | Clamped to a minimum of 60. |
| `MAX_PAGES_PER_POLL` | `5` | DOM fallback only; minimum 1. |
| `DOWNLOAD_TIMEOUT_SECONDS` | `45` | Minimum 1. |
| `JOBVISION_APPLICATION_STATUS` | empty (→ `0`) | Passed to the JobVision API's application filter. |
| `JOBVISION_APPLICATION_SORT_BY` | empty (→ `0`) | Passed to the JobVision API's application filter. |
| `JOBVISION_EXCLUDED_JOB_POST_IDS` | empty | Comma-separated job post IDs to skip, independent of all other gating. |
| `RESUME_ROOT` | `/data/resumes` | Root of the per-profession resume file tree. |
| `SELECTORS_FILE` | — | **Set in `docker-compose.yml` but never read by any Python code.** No functional effect; see [TROUBLESHOOTING.md](TROUBLESHOOTING.md). |

## AI classification (`app/classifier.py`)

| Variable | Default | Notes |
|---|---|---|
| `AI_PROVIDER` | `rules` | `rules` (local keyword scoring, default/safe), `ollama`, or `openai-compatible`. |
| `AI_BASE_URL` | `http://host.docker.internal:11434` | Only used when `AI_PROVIDER` ≠ `rules`. |
| `AI_API_KEY` | empty | Only used by `openai-compatible`. |
| `AI_MODEL` | `qwen2.5:7b` | — |
| `PROFESSION_LABELS` | `سایر` | Comma-separated allow-list; the AI path raises if the model returns a label outside this list. |

## HR requirement filter (`app/jobvision_filter.py`, gated by `app/settings.py`)

| Variable | Default | Notes |
|---|---|---|
| `HR_FILTER_ENABLED` | `false` **(gate)** | When closed, every resume's `filter_status` becomes `UNCLEAR` with a human-review note; no deterministic/AI matching runs. |
| `HR_FILTER_OLLAMA_URL` | value of `AI_BASE_URL` | — |
| `HR_FILTER_OLLAMA_MODEL` | value of `AI_MODEL` | — |

## HR notification webhook (`app/webhook.py`, sender side)

| Variable | Default | Notes |
|---|---|---|
| `WEBHOOK_URL` | empty | Empty disables sending; resume is marked `webhook_status=disabled`. |
| `WEBHOOK_SECRET` | — | HMAC-SHA256 key; must match the receiver's `WEBHOOK_SECRET`. |
| `WEBHOOK_MAX_ATTEMPTS` | `8` | Tracked on the resume row (`webhook_attempts`); **not currently enforced as a retry cap** in `app/main.py` — the field is incremented but nothing stops further attempts once it is exceeded. |
| `HR_FULL_RESUME_WEBHOOK_ENABLED` | `false` **(gate)** | When open, the webhook payload additionally includes the full JobVision application details and the PDF as base64. |
| `WEBHOOK_MAX_PAYLOAD_BYTES` | `262144` | Send raises (and is treated as a retryable error) if exceeded. |

### Webhook receiver (`webhook_receiver.py`, reference implementation)

| Variable | Default | Notes |
|---|---|---|
| `WEBHOOK_SECRET` | empty | If empty, all POSTs are rejected with 404. |
| `WEBHOOK_EVENT_DIR` | `/data/events` | Where accepted events and PDFs are written. |
| `WEBHOOK_MAX_AGE_SECONDS` | `300` | Signature timestamp freshness window. |
| `WEBHOOK_MAX_BODY_BYTES` | `25000000` | Hard request body cap. |

## Company workflow — internal ticketing delivery (`app/company_workflow.py`)

Shared by the JobVision and e-estekhdam delivery paths.

| Variable | Default | Notes |
|---|---|---|
| `COMPANY_WORKFLOW_ENABLED` | `false` **(gate 1)** | Master switch for this feature. |
| `COMPANY_WORKFLOW_SEND_ENABLED` | `false` **(gate 2)** | Independent of gate 1; both must be `true` before a reservation row is even written. |
| `COMPANY_CREATE_ISSUE_URL` | empty | Internal ticketing "create issue" URL. |
| `COMPANY_PROJECT_ID`, `COMPANY_ISSUE_TYPE_ID` | empty | Internal ticketing project/issue-type identifiers. |
| `COMPANY_PRIORITY_LABEL` | `خیلی مهم` | Ticket priority field label (must match an option in the target system). |
| `COMPANY_REQUESTING_UNIT_LABEL` | `اداری` | Ticket custom-field label. |
| `COMPANY_COMMENT_LEVEL_LABEL` | `همه کاربران` | Comment visibility label. |
| `COMPANY_WORKFLOW_TEST_APPLICATION_ID` | empty | When set, a **strict allowlist**: only this one application/application-key is ever delivered, everything else is skipped before reservation. |
| `COMPANY_HR_ACTION_ID` | empty | When set, the created issue is additionally handed to HR via this workflow action; failure to confirm the hand-over raises. |

## e-estekhdam.com adapter (`app/e_estekhdam.py`)

| Variable | Default | Notes |
|---|---|---|
| `E_ESTEKHDAM_ENABLED` | `false` **(gate)** | Master switch; `run_once` is a no-op otherwise. |
| `E_ESTEKHDAM_SELECTORS_FILE` | `/opt/resume-inbox/config/e_estekhdam_selectors.yaml` | DOM selectors for the pipeline UI. |
| `E_ESTEKHDAM_ANALYSIS_ENABLED` | `false` **(gate)** | Enables the AI pre-screen; without it, candidates are collected but never analyzed. |
| `E_ESTEKHDAM_REQUIREMENTS_FILE` | `/opt/resume-inbox/config/e_estekhdam_requirements.yaml` | Per-pipeline matching profiles. |
| `E_ESTEKHDAM_OLLAMA_URL` | value of `AI_BASE_URL` | — |
| `E_ESTEKHDAM_OLLAMA_MODEL` | value of `AI_MODEL` | — |
| `E_ESTEKHDAM_OLLAMA_TIMEOUT_SECONDS` | `600` | — |
| `E_ESTEKHDAM_ZOBIN_AUTO_SEND_ENABLED` | `false` **(gate)** | Required (with `COMPANY_WORKFLOW_ENABLED`/`SEND_ENABLED`) for unattended delivery of multiple matches. |
| `E_ESTEKHDAM_ZOBIN_AUTO_SEND_AFTER` | empty | ISO-8601 cutoff; only matches discovered at/after this time are auto-delivered. Required if auto-send is enabled — delivery is paused with a warning if missing. |

## Divar.ir chat adapter (`app/divar_chat.py`)

| Variable | Default | Notes |
|---|---|---|
| `DIVAR_CHAT_ENABLED` | `false` **(gate)** | Master switch. |
| `DIVAR_CHAT_SEND_ENABLED` | `false` **(gate)** | Independent send gate. |
| `DIVAR_CHAT_AUTO_REPLY_ENABLED` | `false` **(gate)** | Combined with `DIVAR_CHAT_AUTO_REPLY_AFTER` for unattended replies to all qualifying conversations. |
| `DIVAR_CHAT_AUTO_REPLY_AFTER` | empty | ISO-8601 cutoff; conversations first seen before this are never auto-replied to. |
| `DIVAR_CHAT_TEST_CONVERSATION_ID` | empty | Strict single-conversation allowlist, takes priority over auto-reply settings. |
| `DIVAR_CHAT_URL` | `https://divar.ir/chat/` | — |
| `DIVAR_CHAT_REPLY_TEXT` | a generic placeholder (no company name/phone) | Supports literal `\n` sequences, converted to newlines. **Must** be set to the real reply text in `.env`; the committed default is intentionally unaddressed. |

## Panel (`panel/app.py`)

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | — | Required; raises at import time if unset. |
| `PANEL_USERNAME`, `PANEL_PASSWORD` | — | Required; login always fails if either is blank. Compared with `hmac.compare_digest`. |
| `PANEL_SECRET_KEY` | — | Flask session signing key. |

## Monthly bonus automation (`monthly_bonus/run.py`, standalone)

| Variable | Notes |
|---|---|
| `MONTHLY_BONUS_BASE_URL` | Internal ticketing server address, read at script invocation time. |
| `MONTHLY_BONUS_PARENT_KEY`, `MONTHLY_BONUS_PARENT_ID` | Parent-issue identifiers for the recurring sub-task this script creates. |

## Jobinja standalone CLI (`jobinja_standalone/`, standalone)

| Variable | Default | Notes |
|---|---|---|
| `ZOBIN_SEND_ENABLED` | `false` **(gate 1)** | — |
| `ZOBIN_REAL_SUBMISSION_APPROVED` | `false` **(gate 2)** | `jobinja_prepare.py` additionally refuses to run unless both gates are still `false` (it is preparation-only); `zobin_workflow.submit()` requires both `true`. |
| `ZOBIN_TEST_RESUME_ID` | empty | Required by the preparation step. |
| `ZOBIN_UNIT_MAP_JSON` | `{}` | JSON object mapping job → internal unit label. |
| `ZOBIN_PRIORITY_LABEL` | `خیلی مهم` | — |
| `ZOBIN_CREATE_START_URL` | — | Required (raises `KeyError` if unset); internal ticketing "create issue" start URL. |
| `JOBINJA_PDF_DOWNLOAD_SELECTOR` | empty | — |
| `BROWSER_CDP_URL` | `http://127.0.0.1:9222` | Shared with the main collector's CDP endpoint convention. |
