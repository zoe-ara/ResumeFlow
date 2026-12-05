# Security and data handling

This describes mechanisms verified in the committed source. It is not a security certification, and nothing here should be read as a guarantee beyond what is explicitly stated.

## Data retention

| Data | Persisted? | Where | Notes |
|---|---|---|---|
| Resume file (PDF/DOCX) | Yes | Per-tenant filesystem volume, routed by profession | Never stored in PostgreSQL. |
| SHA-256 of resume file | Yes | `resumes.sha256`, used for dedup | — |
| Candidate name | Yes | `resumes.candidate_name` | Shown for HR triage; used for display only, never as a filter decision input. |
| Raw JobVision API response (`GetApplicationDetails2`) | **No** | In-process memory only, for the duration of one scan cycle | Passed to the ticketing comment builder and the optional full-resume webhook payload while in memory, then discarded. |
| Phone number, email | **No** | In-process memory only | Appears only in the internal ticket's comment text and, if `HR_FULL_RESUME_WEBHOOK_ENABLED=true`, the outbound webhook payload — never written to PostgreSQL or application logs. |
| Full AI model response text | Partially | `filter_report` stores structured evidence (matched/unmatched/unclear + short evidence strings) via `compact_filter_report()`; the raw model completion itself is not persisted. | — |
| Structured filter evidence | Yes | `resumes.filter_report`, `e_estekhdam_applications.analysis_report` | Evidence for human review, explicitly not a hiring score (enforced by a `weight: int = 0  # Traceability only` field and comments throughout `app/jobvision_filter.py`). |
| Ticketing issue ID/URL | Yes | `company_workflow_deliveries` | Minimal metadata only — no CV content, no credentials. |
| Free-text "about me" fields sent to the AI model | Partially | Passed through `_redact_supplemental_text()` before being included in any AI prompt, which strips email addresses, Iranian mobile numbers, and URLs via regex, and truncates to 1200 characters. | Regex-based redaction is best-effort, not a formal PII-detection guarantee. |
| Browser session cookies / auth tokens | **No** | Never written to disk, logs, the database, or any outbound payload (`app/jobvision_client.py` explicitly keeps captured auth headers in memory only) | — |

## Authentication and authorization

- **Browser sessions** (JobVision, e-estekhdam.com, Divar.ir) are established entirely by a human operator through noVNC. No code path in this repository performs login, credential entry, CAPTCHA solving, or session-cookie injection.
- **Panel login** (`panel/app.py`) compares the submitted username/password against `PANEL_USERNAME`/`PANEL_PASSWORD` using `hmac.compare_digest` (timing-safe comparison). Session cookies are Flask's signed session cookies (`PANEL_SECRET_KEY`), valid 14 days. There is **no CSRF token** on the login form and **no rate limiting / lockout** on failed login attempts — these are absent, not implemented elsewhere.
- **noVNC** access is password-protected (`NOVNC_PASSWORD`, set via `x11vnc -storepasswd` at container start) but served over plain, unencrypted VNC-over-websocket with no TLS termination in this repository's configuration.
- **File downloads from the panel** are checked against the database: a request for `/files/<company>/<relpath>` only succeeds if a `resumes` (or `e_estekhdam_applications`) row for that exact company and relative path exists, in addition to Flask's own `send_from_directory` path-traversal protection. This prevents browsing the resume volume for paths the database never recorded, even if the path string itself were guessed.

## Network exposure

- `docker-compose.yml` binds the panel (`5000`) and all three noVNC ports (`6080`–`6082`) to `${LAN_BIND_IP}` specifically — not `0.0.0.0` and not loopback-only. A comment in the file explicitly warns against ever changing this to `0.0.0.0`, since that would also expose the service if the host ever gained a public-facing network interface.
- All of these are **plain HTTP** (and plain WebSocket for noVNC) in this repository's configuration — there is no TLS termination, reverse proxy, or certificate configuration included. Encrypting LAN/VPN traffic, if required, is the deploying operator's responsibility and is outside what this codebase implements.
- PostgreSQL is not published to any host port in `docker-compose.yml`; it is reachable only on the internal `backend` Docker network.

## Outbound webhook signing (`app/webhook.py`, `webhook_receiver.py`)

- Each webhook POST is signed: `HMAC-SHA256(secret, f"{timestamp}.{body}")`, sent as `X-Resume-Signature: sha256=<hex>` alongside `X-Resume-Timestamp`.
- The reference receiver verifies the signature with `hmac.compare_digest` and rejects requests whose timestamp is more than `WEBHOOK_MAX_AGE_SECONDS` (default 300s) away from the receiver's clock — this bounds replay of a captured request to that window; it is not a nonce-based replay defense, so a resend within the freshness window would be re-accepted.
- The receiver enforces a request body size cap (`WEBHOOK_MAX_BODY_BYTES`) before reading the body, and restricts accepted events to an explicit allowlist (`event == "resume.hr_review_ready"`, `filter_status` in `{MATCH_FOR_HR_REVIEW, UNCLEAR}`).
- The receiver's `log_message` is overridden to a no-op specifically so that request logging never captures candidate data or signed bodies.

## Delivery idempotency and HR decision boundary

- Every automated delivery into the internal ticketing system is preceded by a database reservation (`INSERT ... ON CONFLICT DO NOTHING`) committed *before* any external write, so a crash or retry between reservation and completion cannot result in a duplicate ticket; it results in `manual_review` instead, with no automatic retry.
- The AI model used for requirement-evidence extraction and for e-estekhdam pre-screening is explicitly instructed and architecturally constrained to never render a final decision: in the JobVision path, Python always computes `MATCH_FOR_HR_REVIEW` / `UNCLEAR` / `NO_MATCH` from deterministic checks plus AI evidence on individually unresolved requirements — the AI response is never read as a status directly. Prompts in both `app/jobvision_filter.py` and `app/e_estekhdam.py` explicitly state the task is evidence-for-human-review, not a hiring decision.

## Secrets handling

- `.gitignore` excludes `.env`, `.env.*`, `*.env`, private keys, and common credential file patterns; `.env.example` is explicitly excluded from that ignore rule and is checked to contain placeholders only.
- No secret value (database password, webhook secret, panel password, VNC password, AI API key) is hardcoded anywhere in the committed Python source — all are read from the environment with either no default or an explicit `CHANGE_ME_*` placeholder in `.env.example`.
- `app/jobvision_client.py` captures only a short-lived authorization header observed from the browser's own outgoing request; this is kept in a process-local dict and is never logged, persisted, or exposed in any payload.

## Explicitly not implemented / out of scope

- No encryption at rest for the PostgreSQL volume or the resume file volumes beyond whatever the underlying host/filesystem provides.
- No audit log of who viewed or downloaded a resume through the panel beyond the application's own `logs`.
- No automated secret rotation.
- No formal PII-detection or anonymization beyond the specific regexes in `_redact_supplemental_text()`.
