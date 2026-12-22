# ResumeFlow

ResumeFlow is an internal, human-in-the-loop resume intake and HR-review-queue system. It automates the mechanical parts of collecting job applications from multiple external recruiting platforms, filtering them against per-position requirements, and routing candidates that merit review into the organization's internal ticketing system — without ever making an automated hiring or rejection decision itself.

The system operates three independent tenant deployments (`main`, `saba`, `borna`) of the same container image, each bound to its own externally-managed login session, sharing one PostgreSQL database and one read-only review panel.

> **Status:** internal operational tool. "ResumeFlow" is a provisional name used for this documentation set; it does not appear in the source code or configuration.

## Purpose and scope

**Implemented:**
- Automated collection of job applications from JobVision (via its employer API, with a DOM-scraping fallback) and e-estekhdam.com (via DOM scraping of the employer pipeline UI).
- Deterministic, auditable matching of structured candidate data against per-position requirements, escalating only genuinely ambiguous requirements to a local LLM for evidence extraction.
- Opt-in, idempotent delivery of review-ready candidates (with the original PDF and a structured summary) into an internal Jira-based ticketing system.
- An opt-in, signed webhook for notifying an internal HR system when a resume is ready for review.
- An opt-in, gated auto-responder for inbound Divar.ir chat messages.
- A shared, read-only web panel for HR to browse collected resumes and their review status by tenant, platform, and job posting.

**Explicitly out of scope / not implemented:**
- No automated hiring, rejection, ranking, or scoring decision is ever made. Every classification is routed to a human for a final decision.
- No credential management, login automation, or CAPTCHA/bot-detection bypass. All sessions are established manually by a human operator through the embedded noVNC desktop; the system only reuses an already-authenticated browser context.
- No autonomous retry of ambiguous or failed deliveries — these are parked as `manual_review` and require explicit human/operator action.

## Screenshots

The read-only HR panel, shown in [demo mode](docs/DEMO.md) — all companies, postings and candidates are fictional, auto-generated data.

| Companies | Job sites per company |
| --- | --- |
| ![Company selection screen of the demo panel](docs/images/01-companies.png) | ![Job sites available for one company](docs/images/02-job-sites.png) |

| Job postings with match counts | Resumes of one posting with review status |
| --- | --- |
| ![List of job postings with resume and match counts](docs/images/03-job-postings.png) | ![Resumes received for one posting with HR-review status](docs/images/04-resumes.png) |

## Architecture

```mermaid
flowchart TB
    subgraph Operator["Human operator"]
        NoVNC["noVNC browser session\n(manual login per tenant)"]
    end

    subgraph Tenant["Per-tenant container (x3: main / saba / borna)"]
        Chromium["Chromium\n(CDP :9222)"]
        Collector["Python collector\n(app.main)"]
        Chromium <--> Collector
    end

    DB[("PostgreSQL\n(shared)")]
    Panel["Flask panel\n(read-only)"]
    Webhook["Webhook receiver\n(manual deployment)"]
    Ollama["Ollama / OpenAI-compatible\nLLM endpoint"]
    HR["Internal HR system"]
    Ticketing["Internal ticketing system\n(Jira-based)"]

    JobVision["JobVision\n(employer API/UI)"]
    Estekhdam["e-estekhdam.com\n(employer UI)"]
    Divar["Divar.ir chat"]

    NoVNC -- "authenticates" --> Chromium
    Collector -- "resume data, evidence, status" --> DB
    Collector -- "signed HMAC event" --> Webhook --> HR
    Collector -- "create issue + attach PDF" --> Ticketing
    Collector -- "ambiguous-requirement evidence" --> Ollama
    Chromium -- "authenticated session" --> JobVision
    Chromium -- "authenticated session" --> Estekhdam
    Chromium -- "authenticated session" --> Divar
    Panel -- "read-only SELECT" --> DB
    Panel -- "serves downloaded PDFs" --> HRUser["HR reviewer (browser)"]
```

Each tenant container runs its own Chromium instance and Python process (via `supervisord`), driven by an operator-authenticated session visible through noVNC. The collector connects to that same Chromium instance over the Chrome DevTools Protocol — it never opens or authenticates a browser context itself.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for component responsibilities, data-flow diagrams per integration, and the database schema.

## Key components

| Component | Responsibility |
|---|---|
| `app/collector.py` | JobVision resume discovery, download, dedup, and dispatch |
| `app/classifier.py` | Profession classification (keyword rules, or optional LLM) |
| `app/jobvision_filter.py` | Deterministic + AI-assisted requirement matching |
| `app/jobvision_client.py` | Read-only JobVision API client (session reused from the browser) |
| `app/company_workflow.py` | Idempotent delivery of review-ready candidates into the internal ticketing system |
| `app/e_estekhdam.py` | e-estekhdam.com pipeline discovery, optional AI pre-screen, delivery |
| `app/divar_chat.py` | Gated auto-reply to inbound Divar.ir chats |
| `app/webhook.py` / `webhook_receiver.py` | Signed HR notification webhook (sender + reference receiver) |
| `panel/app.py` | Read-only HR review panel (Flask) |
| `jobinja_standalone/` | Standalone, manually-run Jobinja.ir → ticketing CLI (outside Docker Compose) |
| `monthly_bonus/run.py` | Standalone, manually-run internal ticketing automation (unrelated to resume processing) |

## Technology stack

- **Language/runtime:** Python 3.12
- **Browser automation:** Playwright (sync API), Chromium, connected over CDP to an operator-authenticated session
- **Database:** PostgreSQL 16, accessed via SQLAlchemy 2.x (collector) and psycopg 3 (panel)
- **Web panel:** Flask 3.x + Gunicorn
- **Remote desktop access:** Xvfb, fluxbox, x11vnc, noVNC/websockify
- **Optional AI:** Ollama (local) or an OpenAI-compatible endpoint, used only for evidence extraction on otherwise-ambiguous requirements — never for the final match/reject decision
- **Document parsing:** `pypdf`, `python-docx`
- **Testing:** `pytest`
- **Orchestration:** Docker Compose (collector tenants, panel, database); the webhook receiver and the standalone tools are deployed manually outside Compose — see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)

## Supported integrations

| Integration | Direction | Mechanism |
|---|---|---|
| JobVision | Inbound (applications) | Authenticated employer API, DOM fallback |
| e-estekhdam.com | Inbound (applications) | DOM scraping of the employer pipeline UI |
| Divar.ir | Inbound + outbound (chat) | DOM automation, gated auto-reply |
| Internal ticketing system (Jira-based) | Outbound | Browser form automation against an already-authenticated session |
| Internal HR system | Outbound | Signed HTTP webhook |
| Ollama / OpenAI-compatible LLM | Internal | HTTP API, used only for requirement-evidence extraction |

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — components, data flow, database schema
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — environment setup, Docker Compose, manual deployment steps
- [docs/CONFIGURATION.md](docs/CONFIGURATION.md) — full environment variable reference
- [docs/SECURITY.md](docs/SECURITY.md) — data handling, authentication, signing, network exposure
- [docs/TESTING.md](docs/TESTING.md) — running the test suite, known gaps
- [docs/DEMO.md](docs/DEMO.md) — run the panel locally with fictional demo data
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — operational issues and known dead/legacy artifacts

## Known limitations

This project has several verified gaps between its configuration/tests and its actual implementation — see [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md#known-dead-or-legacy-artifacts) for the full, verified list. In summary: two test modules in `tests/` do not pass against the current code, one database table is created but never used, one mounted configuration file is never read by the application, and two Dockerfiles are unreferenced duplicates. None of these affect the production data-handling or delivery-gating logic described above.
