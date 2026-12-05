# Architecture

This document describes verified, implemented behavior only. Where behavior depends on runtime configuration (feature flags), that dependency is called out explicitly.

## Component responsibilities

| Component | Type | Responsibility | Writes to |
|---|---|---|---|
| `app/main.py` | Process entrypoint | Runs the collector and the e-estekhdam/Divar adapters in a fixed poll loop; isolates failures per adapter | — |
| `app/collector.py` | Core | JobVision discovery, download, dedup, classification, filter dispatch, delivery/webhook triggering | `resumes`, `company_workflow_deliveries` |
| `app/classifier.py` | Core | Profession labeling (keyword rules by default; optional Ollama/OpenAI-compatible call) | — |
| `app/jobvision_client.py` | Core | Read-only JobVision employer API client; reuses headers observed from the live browser session | — |
| `app/jobvision_filter.py` | Core | Deterministic requirement checks (locality, military status, skills, education) plus AI-assisted evidence extraction for anything left unresolved | — |
| `app/company_workflow.py` | Core | Idempotent, gated delivery of a review-ready candidate into the internal ticketing system; shared by the JobVision and e-estekhdam paths | `company_workflow_deliveries` |
| `app/e_estekhdam.py` | Adapter | e-estekhdam.com pipeline discovery, optional AI pre-screen, PDF retrieval, delivery dispatch | `e_estekhdam_applications`, `company_workflow_deliveries` |
| `app/divar_chat.py` | Adapter | Discovers inbound Divar.ir conversations and, when gated open, sends one fixed auto-reply per conversation | `divar_chat_conversations`, `divar_chat_adapter_state` |
| `app/webhook.py` | Core | Builds and signs the HR notification payload | — (HTTP only) |
| `webhook_receiver.py` | Reference receiver | Verifies signature/freshness, persists the event + PDF to local disk | local filesystem only |
| `app/db.py` | Core | Engine/session setup; additive, idempotent schema migration at startup | `resumes` (DDL) |
| `app/files.py` | Core | Text extraction, SHA-256 hashing, path-safe file routing | local filesystem |
| `app/healthcheck.py` | Operational | Container health check (CDP reachability + DB connectivity) | — |
| `panel/app.py` | Core | Read-only, authenticated HR review panel | — (SELECT only) |
| `jobinja_standalone/*` | Standalone tool | Manual, operator-run Jobinja.ir → ticketing preparation/submission, outside Docker Compose | local JSON files |
| `monthly_bonus/run.py` | Standalone tool | Manual/cron-run internal ticketing automation unrelated to resume processing | local JSON + `docker exec` into the collector container |

## Multi-tenancy model

Three Docker Compose services (`collector`, `collector-saba`, `collector-borna`) run the **same image** with different `.env` files, each holding its own `COMPANY_SLUG` and its own browser profile/resume volume. All three share one PostgreSQL database; every row they write is tagged with `company` (the tenant slug), which is the only thing separating tenants at the data layer — there is no database-level tenant isolation (no separate schemas, no row-level security). The read-only panel filters by this `company` column per request path (`/<company>/...`).

## Data flow: JobVision resume intake and review

```mermaid
sequenceDiagram
    participant Op as Operator (noVNC)
    participant Chr as Chromium (shared session)
    participant Col as Collector
    participant JV as JobVision API
    participant DB as PostgreSQL
    participant AI as Ollama/OpenAI-compatible
    participant Tkt as Internal ticketing
    participant HR as Internal HR webhook

    Op->>Chr: Manual login (one-time / as needed)
    loop Every POLL_INTERVAL_SECONDS
        Col->>Chr: Open temp tab, reload jobs list
        Chr->>JV: Authenticated request (observed)
        Col->>JV: List active job posts, filtered application IDs
        Col->>DB: Upsert discovered application (status=discovered)
        Col->>Chr: Open application detail tab
        Chr->>JV: Download resume file
        Col->>Col: SHA-256 hash, dedup check, text extraction
        Col->>Col: Classify profession (rules or AI)
        Col->>JV: Fetch structured CV detail + job requirements
        Col->>Col: Deterministic requirement checks
        opt Requirement left unresolved
            Col->>AI: Evidence-only prompt (no identifiers)
            AI-->>Col: matched/unmatched/unclear evidence
        end
        Col->>DB: Store filter_status + filter_report (evidence only)
        alt filter_status == MATCH_FOR_HR_REVIEW
            opt Company workflow enabled and send-gate open
                Col->>Tkt: Reserve delivery (idempotency row)
                Col->>Tkt: Create issue, attach PDF, post comment
                Tkt-->>Col: Confirmed issue URL
                Col->>DB: Mark delivery completed
            end
            opt Webhook configured
                Col->>HR: HMAC-signed resume.hr_review_ready event
            end
        end
    end
```

Key properties, verified in `app/collector.py` and `app/company_workflow.py`:
- The AI model never sets the final `MATCH_FOR_HR_REVIEW` / `UNCLEAR` / `NO_MATCH` status — that is always computed in Python from deterministic checks plus AI evidence on *unresolved* requirements only.
- Delivery to the ticketing system is skipped entirely unless `COMPANY_WORKFLOW_ENABLED=true` **and** `COMPANY_WORKFLOW_SEND_ENABLED=true`; a Postgres reservation row (`company_workflow_deliveries`) is written only once both are true, preventing duplicate sends across retries or restarts.
- An ambiguous or unverifiable result from the ticketing system (e.g., the created issue's URL can't be parsed, or the attachment doesn't confirm) is recorded as `manual_review` and is **not** retried automatically.
- An expired ticketing-system login is detected before reservation (`is_ready()` check) and the resume is left in `awaiting_zobin` status so the next cycle retries — it does not consume the application's single delivery attempt.

## Data flow: e-estekhdam.com

Follows the same shared `company_workflow.py` delivery path, with its own discovery/collection cycle and its own gates:

- Position discovery is automatic (paginated scrape of `/works`); no manually maintained job list is required for discovery, though `config/e_estekhdam_jobs.yaml`/`config/e_estekhdam_requirements.yaml` configure per-pipeline AI matching profiles.
- A candidate's structured review status (`analysis_status`) is computed by `_analyze()`, an LLM call against the configured requirement profile — unlike the JobVision path, there is no deterministic pre-check layer here; if no profile is configured for a pipeline, every readable resume is forwarded for human review rather than silently dropped.
- Delivery (`_dispatch_pending_matches`) requires the company workflow send-gate open **and** either a single `COMPANY_WORKFLOW_TEST_APPLICATION_ID` allowlist entry or an explicit `E_ESTEKHDAM_ZOBIN_AUTO_SEND_ENABLED=true` with a cutoff timestamp (`E_ESTEKHDAM_ZOBIN_AUTO_SEND_AFTER`) — this prevents a first run from mass-delivering a backlog of historical applications.

## Data flow: Divar.ir chat auto-reply

- On first run, every existing conversation is recorded as `baseline` (not repliable) rather than `pending`, so enabling the adapter on a Divar account with existing chat history does not trigger a wave of replies to old conversations.
- Subsequent runs record new conversations as `pending`.
- A reply is only sent when `DIVAR_CHAT_SEND_ENABLED=true` and either a single test conversation ID matches, or `DIVAR_CHAT_AUTO_REPLY_ENABLED=true` with a conversation `first_seen_at` at or after `DIVAR_CHAT_AUTO_REPLY_AFTER`.
- The reply text is read from `DIVAR_CHAT_REPLY_TEXT`; the in-code default is an unaddressed placeholder (no company name or phone number), since this file is committed to version control.

## Database schema

All tables live in one shared PostgreSQL database. There is no migration runner; schema changes are applied by a mix of the numbered files under `migrations/` (applied manually) and additive `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` statements executed at process startup by `app/db.py`, `app/e_estekhdam.py`, `app/divar_chat.py`, and `panel/app.py`.

```mermaid
erDiagram
    resumes {
        int id PK
        text source_url
        string candidate_name
        string sha256
        string status
        string profession
        int job_post_id
        int application_id
        string filter_status
        text filter_report
        text company
        text job_title
    }
    company_workflow_deliveries {
        text application_id PK
        text state
        uuid reservation_id
        text issue_id
        text issue_url
        text failure_code
        text source "jobvision | e-estekhdam"
        text delivery_key
    }
    e_estekhdam_applications {
        text application_key PK
        text pipeline_id
        text applicant_id
        text candidate_name
        text analysis_status
        text analysis_report
        text resume_relative_path
        text company
    }
    divar_chat_conversations {
        text conversation_id PK
        text state "baseline|pending|reserved|completed|manual_review"
        timestamptz first_seen_at
        timestamptz replied_at
        text company
    }
    divar_chat_adapter_state {
        text state_key PK
        text state_value
    }
    e_estekhdam_zobin_deliveries {
        text application_key PK
        text status
        text zobin_issue_key
    }

    resumes ||--o{ company_workflow_deliveries : "application_id (JobVision path)"
    e_estekhdam_applications ||--o{ company_workflow_deliveries : "application_key = delivery_key (e-estekhdam path)"
```

**`e_estekhdam_zobin_deliveries`** (created by `migrations/003_e_estekhdam_zobin_deliveries.sql` and redundantly re-created by `app/e_estekhdam.py`) is **not used by any current code path** — no code reads or writes rows in it. e-estekhdam delivery idempotency is instead tracked through the shared `company_workflow_deliveries` table (extended for multi-source use by `migrations/005_e_estekhdam_delivery_key.sql`, via its `source` and `delivery_key` columns). This table should be treated as legacy; see [TROUBLESHOOTING.md](TROUBLESHOOTING.md#known-dead-or-legacy-artifacts).

Resume files themselves are **not** stored in PostgreSQL — only a SHA-256 hash and a relative filesystem path (`resumes.relative_path`, `e_estekhdam_applications.resume_relative_path`) are persisted. The files live on a per-tenant Docker volume, mounted read-only into the panel container.

## Standalone tools (outside the Docker Compose stack)

`jobinja_standalone/` and `monthly_bonus/run.py` are plain Python scripts, not containerized and not started by `docker-compose.yml`. Both reuse the collector's already-authenticated Chromium session over the same CDP endpoint, and both target the same internal ticketing system as `company_workflow.py`, but neither shares its database tables or Python modules — they are independent, operator-invoked tools. See [DEPLOYMENT.md](DEPLOYMENT.md#standalone-tools) for how they are actually run.
