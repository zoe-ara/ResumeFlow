"""Synchronous, read-only e-estekhdam adapter for the deployed collector."""
from __future__ import annotations
import logging
import os
import json
import hashlib
import re
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urljoin
import requests
import yaml
from playwright.sync_api import sync_playwright
from sqlalchemy import text

from .company_workflow import (
    CompanySettings,
    CompanyWorkflow,
    ResumeForDelivery,
    SqlAlchemyDeliveryStore,
    SyncPlaywrightCompanyGateway,
)

log = logging.getLogger(__name__)
MATCH_FOR_HR_REVIEW = "MATCH_FOR_HR_REVIEW"
WORKS_URL = "https://emp.e-estekhdam.com/works?nc=2"
MAX_WORKS_PAGES = 30
_PIPELINE_HREF = re.compile(r"/hr/pipelines/(\d+)")

@dataclass(frozen=True)
class Job:
    pipeline_id: str
    name: str
    list_url: str

@dataclass(frozen=True)
class AdapterSettings:
    enabled: bool
    selectors_file: Path
    cdp_url: str
    analysis_enabled: bool
    requirements_file: Path
    ollama_url: str
    ollama_model: str
    ollama_timeout_seconds: int
    company_slug: str = "main"

    @classmethod
    def from_env(cls) -> "AdapterSettings":
        get = os.environ.get
        return cls(get("E_ESTEKHDAM_ENABLED", "false").lower() == "true",
                   Path(get("E_ESTEKHDAM_SELECTORS_FILE", "/opt/resume-inbox/config/e_estekhdam_selectors.yaml")),
                   get("BROWSER_CDP_URL", "http://127.0.0.1:9222"),
                   get("E_ESTEKHDAM_ANALYSIS_ENABLED", "false").lower() == "true",
                   Path(get("E_ESTEKHDAM_REQUIREMENTS_FILE", "/opt/resume-inbox/config/e_estekhdam_requirements.yaml")),
                   get("E_ESTEKHDAM_OLLAMA_URL", "http://host.docker.internal:11434"),
                   get("E_ESTEKHDAM_OLLAMA_MODEL", "qwen2.5:7b"),
                   int(get("E_ESTEKHDAM_OLLAMA_TIMEOUT_SECONDS", "600")),
                   get("COMPANY_SLUG", "main").strip() or "main")

def application_key(pipeline_id: str, applicant_id: str) -> str:
    if not pipeline_id or not applicant_id:
        raise ValueError("pipeline_id and applicant_id are required")
    return f"e-estekhdam:{pipeline_id}:{applicant_id}"

def discover_jobs(page, selectors: dict) -> list[Job]:
    """Find every open position for whichever account is logged in.

    Replaces a manually maintained pipeline list: HR can open or close
    positions on e-estekhdam without anyone updating collector config.
    """
    jobs: list[Job] = []
    seen: set[str] = set()
    # The list is paginated; stop at the first page that adds no new position.
    for page_number in range(1, MAX_WORKS_PAGES + 1):
        url = WORKS_URL if page_number == 1 else f"{WORKS_URL}&page={page_number}"
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        if page.locator(selectors["captcha_marker"]).count() or page.locator(selectors["login_marker"]).count():
            log.warning("e_estekhdam_paused_manual_login_required_on_works_page")
            return []
        known = len(seen)
        links = page.locator("a[href*='/hr/pipelines/']")
        for index in range(links.count()):
            link = links.nth(index)
            href = link.get_attribute("href")
            match = href and _PIPELINE_HREF.search(href)
            if not match or match.group(1) in seen:
                continue
            seen.add(match.group(1))
            title_lines = link.inner_text().strip().splitlines()
            jobs.append(Job(
                pipeline_id=match.group(1),
                name=title_lines[0] if title_lines else match.group(1),
                list_url=f"https://emp.e-estekhdam.com/hr/pipelines/{match.group(1)}?nc=2",
            ))
        if len(seen) == known:
            break
    return jobs

def load_requirements(path: Path) -> dict:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("pipelines", {})

def _analyze(resume_text: str, profile: dict, settings: AdapterSettings) -> dict:
    """Return a review recommendation, never an automated rejection decision."""
    prompt = {
        "task": "Compare a CV with this job profile for human HR review only. Do not make a hiring decision or rank people.",
        "job": profile,
        "cv": resume_text[:18000],
        "output": {"status": "MATCH_FOR_HR_REVIEW or UNCLEAR or NOT_MATCH", "matched": ["evidence"], "missing": ["requirement"], "summary_fa": "short Persian summary"},
    }
    response = requests.post(f"{settings.ollama_url.rstrip('/')}/api/generate", json={
        "model": settings.ollama_model,
        "prompt": json.dumps(prompt, ensure_ascii=False),
        "format": "json",
        "stream": False,
        # A concise deterministic report is more reliable on the server CPU
        # than allowing a long free-form completion.
        "options": {"temperature": 0, "num_predict": 400},
    }, timeout=(10, settings.ollama_timeout_seconds))
    response.raise_for_status()
    report = json.loads(response.json()["response"])
    if report.get("status") not in {"MATCH_FOR_HR_REVIEW", "UNCLEAR", "NOT_MATCH"}:
        raise ValueError("invalid analysis status")
    return report

def _schema(session) -> None:
    session.execute(text("""CREATE TABLE IF NOT EXISTS e_estekhdam_applications (
      application_key TEXT PRIMARY KEY, pipeline_id TEXT NOT NULL, applicant_id TEXT NOT NULL,
      candidate_name TEXT, title TEXT, location TEXT, source_url TEXT NOT NULL,
      discovered_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"""))
    session.execute(text("ALTER TABLE e_estekhdam_applications ADD COLUMN IF NOT EXISTS analysis_status TEXT"))
    session.execute(text("ALTER TABLE e_estekhdam_applications ADD COLUMN IF NOT EXISTS analysis_report TEXT"))
    session.execute(text("ALTER TABLE e_estekhdam_applications ADD COLUMN IF NOT EXISTS analysis_updated_at TIMESTAMPTZ"))
    # Read by the panel app only; which company's container last saw this applicant.
    session.execute(text("ALTER TABLE e_estekhdam_applications ADD COLUMN IF NOT EXISTS company TEXT"))
    session.execute(text("CREATE INDEX IF NOT EXISTS ix_e_estekhdam_company ON e_estekhdam_applications (company)"))
    # Set only for matched candidates, when their PDF is downloaded for Zobin delivery.
    session.execute(text("ALTER TABLE e_estekhdam_applications ADD COLUMN IF NOT EXISTS resume_relative_path TEXT"))
    session.execute(text("""CREATE TABLE IF NOT EXISTS e_estekhdam_zobin_deliveries (
      application_key TEXT PRIMARY KEY, state TEXT NOT NULL CHECK (state IN ('reserved','completed','manual_review')),
      issue_key TEXT, failure_code TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
      updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"""))
    session.commit()

def _value(card, selector: str) -> str:
    node = card.locator(selector).first
    return node.inner_text().strip() if node.count() else ""


def _resume_path(key: str, suggested_filename: str) -> Path:
    """Use a non-PII persistent filename for the file attached to Zobin."""
    suffix = Path(suggested_filename).suffix.lower() or ".pdf"
    if suffix not in {".pdf", ".doc", ".docx"}:
        suffix = ".pdf"
    token = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
    destination = Path("/data/resumes/e_estekhdam")
    destination.mkdir(parents=True, exist_ok=True)
    return destination / f"e-estekhdam-{token}{suffix}"


def _pending_matches(session, pipeline_ids: list[str], discovered_after: str | None = None):
    # The database is shared between company containers, so each one may only
    # deliver applications from positions its own logged-in account can see.
    query = """SELECT application_key, candidate_name, title, source_url, analysis_report
        FROM e_estekhdam_applications application
        WHERE analysis_status=:match AND pipeline_id = ANY(:pipeline_ids) AND NOT EXISTS (
          SELECT 1 FROM company_workflow_deliveries delivery
          WHERE delivery.application_id=application.application_key)
    """
    parameters = {"match": MATCH_FOR_HR_REVIEW, "pipeline_ids": pipeline_ids}
    if discovered_after:
        query += " AND discovered_at >= CAST(:discovered_after AS timestamptz)"
        parameters["discovered_after"] = discovered_after
    query += " ORDER BY discovered_at ASC"
    return session.execute(text(query), parameters).mappings().all()


def _download_resume_pdf(page, selector: str, key: str) -> Path:
    """Fetch the authenticated PDF URL generated by e-estekhdam's React UI.

    The control opens a new tab through window.open rather than emitting a
    browser download event, so Playwright's expect_download() never resolves.
    The browser-context request client shares the authenticated cookie jar.
    """
    link = page.locator(selector).first
    if not link.count():
        raise RuntimeError("resume_download_control_missing")
    page.evaluate("window.__eEstekhdamPdfUrl=null; window.open=(url,name)=>{window.__eEstekhdamPdfUrl=url; return null}")
    link.evaluate("(element) => element.click()")
    pdf_url = page.evaluate("window.__eEstekhdamPdfUrl")
    if not isinstance(pdf_url, str) or not pdf_url:
        raise RuntimeError("resume_download_url_missing")
    response = page.context.request.get(pdf_url, timeout=45000)
    if not response.ok or "pdf" not in response.headers.get("content-type", "").lower():
        raise RuntimeError("resume_pdf_request_unconfirmed")
    pdf_path = _resume_path(key, ".pdf")
    pdf_path.write_bytes(response.body())
    return pdf_path


def _dispatch_pending_matches(context, selectors: dict, session_factory, pipeline_ids: list[str]) -> None:
    """Deliver a reviewed e-estekhdam match through explicit gates.

    e-estekhdam has its own test-application allowlist
    (E_ESTEKHDAM_WORKFLOW_TEST_APPLICATION_ID), independent of the shared
    COMPANY_WORKFLOW_TEST_APPLICATION_ID used by the JobVision pipeline and
    other sources — clearing one never changes what the other is allowed to
    send. Default mode requires one exact e-estekhdam application key.
    Automatic mode requires an additional, e-estekhdam-specific opt-in and a
    cutoff timestamp.
    """
    company_settings = CompanySettings.from_env()
    auto_send = os.environ.get("E_ESTEKHDAM_ZOBIN_AUTO_SEND_ENABLED", "false").lower() == "true"
    auto_send_after = os.environ.get("E_ESTEKHDAM_ZOBIN_AUTO_SEND_AFTER", "").strip()
    test_application_id = os.environ.get("E_ESTEKHDAM_WORKFLOW_TEST_APPLICATION_ID", "").strip()
    if not (company_settings.enabled and company_settings.send_enabled):
        return
    if not auto_send and not test_application_id:
        return
    if auto_send and not auto_send_after:
        log.warning("e_estekhdam_auto_delivery_paused_missing_cutoff")
        return
    # A scoped copy for e-estekhdam's own dispatch calls only: CompanyWorkflow.dispatch()
    # re-checks test_application_id internally, so this keeps that check aligned
    # with e-estekhdam's own key instead of the shared one meant for other sources.
    dispatch_settings = replace(company_settings, test_application_id=test_application_id)
    with session_factory() as session:
        pending = _pending_matches(session, pipeline_ids, auto_send_after if auto_send else None)
        if test_application_id:
            pending = [row for row in pending if row["application_key"] == test_application_id]
        if not pending:
            return
        # An expired Zobin login must not use up each application's single delivery attempt.
        probe = context.new_page()
        try:
            if not SyncPlaywrightCompanyGateway(probe, dispatch_settings).is_ready():
                log.warning("e_estekhdam_delivery_paused_zobin_login_required")
                return
        finally:
            probe.close()
        for application in pending:
            key = application["application_key"]
            detail = context.new_page()
            company_page = None
            try:
                detail.goto(application["source_url"], wait_until="domcontentloaded", timeout=60000)
                detail.wait_for_timeout(2500)
                cv = detail.locator(".cv-main").first
                if not cv.count() or not detail.locator(selectors["download_link"]).count():
                    store = SqlAlchemyDeliveryStore(session)
                    if store.reserve(key, str(uuid.uuid4())):
                        store.manual_review(key, "detail_or_download_missing")
                    log.warning("e_estekhdam_delivery_manual_review_required key=%s reason=detail_or_download_missing", key)
                    continue
                pdf_path = _download_resume_pdf(detail, selectors["download_link"], key)
                # Shown only in the panel; saved as soon as the file exists,
                # independent of whether delivery to Zobin itself succeeds below.
                session.execute(text("""UPDATE e_estekhdam_applications SET resume_relative_path=:path
                  WHERE application_key=:key"""),
                  {"path": str(pdf_path.relative_to("/data/resumes")), "key": key})
                session.commit()
                report = json.loads(application["analysis_report"] or "{}")
                candidate_name = application["candidate_name"] or "متقاضی e-estekhdam"
                resume = ResumeForDelivery(
                    application_id=key,
                    job_title=application["title"] or "فرصت شغلی e-estekhdam",
                    cv_detail={"basicInfo": {"fullName": candidate_name, "aboutMe": cv.inner_text()[:18000]}},
                    application_details={"source_url": application["source_url"]},
                    ai_report=report,
                    pdf_path=pdf_path,
                    source_label="e-estekhdam",
                    source_url=application["source_url"],
                )
                company_page = context.new_page()
                result = CompanyWorkflow(
                    dispatch_settings,
                    SqlAlchemyDeliveryStore(session),
                    SyncPlaywrightCompanyGateway(company_page, dispatch_settings),
                ).dispatch(MATCH_FOR_HR_REVIEW, resume)
                log.info("e_estekhdam_delivery_result key=%s result=%s", key, result)
            except Exception as exc:
                # The workflow changes ambiguous company-side results to
                # manual_review after reservation.  Before reservation, this
                # simply leaves the match pending for a later controlled retry.
                log.warning("e_estekhdam_delivery_unavailable key=%s error=%s", key, type(exc).__name__)
            finally:
                if company_page is not None:
                    company_page.close()
                detail.close()

def run_once(session_factory) -> int:
    settings = AdapterSettings.from_env()
    if not settings.enabled:
        return 0
    selectors = yaml.safe_load(settings.selectors_file.read_text(encoding="utf-8"))
    requirements = load_requirements(settings.requirements_file) if settings.analysis_enabled else {}
    stored = 0
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(settings.cdp_url)
        page = browser.contexts[0].new_page()
        try:
            with session_factory() as session:
                _schema(session)
            jobs = discover_jobs(page, selectors)
            if not jobs:
                log.warning("e_estekhdam_no_positions_discovered")
                return stored
            log.info("e_estekhdam_positions_discovered count=%s", len(jobs))
            for job in jobs:
                page.goto(job.list_url, wait_until="domcontentloaded", timeout=60000)
                # The pipeline UI is a client-rendered page; wait for its shell
                # before judging authentication or reading candidate cards.
                page.wait_for_timeout(3000)
                if page.locator(selectors["captcha_marker"]).count() or page.locator(selectors["login_marker"]).count():
                    log.warning("e_estekhdam_paused_manual_login_required pipeline=%s", job.pipeline_id)
                    return stored
                if not page.locator(selectors["logged_in_marker"]).count():
                    # One slow or unusual position must not block the others or delivery.
                    log.warning("e_estekhdam_unknown_access_state pipeline=%s", job.pipeline_id)
                    continue
                cards = page.locator(selectors["candidate_cards"])
                with session_factory() as session:
                    for index in range(cards.count()):
                        card = cards.nth(index)
                        link = card.locator(selectors["candidate_link"]).first
                        reference = link.get_attribute("data-for") if link.count() else None
                        applicant_id = reference.removesuffix("_show") if reference and reference.endswith("_show") else None
                        if not applicant_id:
                            continue
                        href = link.get_attribute("href") if link.count() else page.url
                        key = application_key(job.pipeline_id, applicant_id)
                        inserted = session.execute(text("""INSERT INTO e_estekhdam_applications
                          (application_key,pipeline_id,applicant_id,candidate_name,title,location,source_url,company)
                          VALUES (:key,:pipeline,:applicant,:name,:title,:location,:url,:company)
                          ON CONFLICT (application_key) DO UPDATE SET candidate_name=EXCLUDED.candidate_name,
                          title=EXCLUDED.title, location=EXCLUDED.location, source_url=EXCLUDED.source_url,
                          company=EXCLUDED.company, updated_at=now()
                          RETURNING (xmax = 0) AS inserted"""), {"key": key, "pipeline": job.pipeline_id, "applicant": applicant_id,
                           "name": _value(card, selectors["candidate_link"]),
                           "title": job.name,
                           "location": _value(card, selectors.get("location", ":scope > never-match")),
                           "url": urljoin(page.url, href or page.url),
                           "company": settings.company_slug}).scalar_one()
                        if inserted and settings.analysis_enabled:
                            _analyze_new_candidate(page.context, key, urljoin(page.url, href or page.url), requirements.get(job.pipeline_id, {}), settings, session)
                        stored += 1
                    session.commit()
                log.info("e_estekhdam_pipeline_collected pipeline=%s count=%s", job.pipeline_id, cards.count())
            # The main company delivers from its own retrying loop (zobin_dispatch_loop).
            if settings.company_slug != "main":
                _dispatch_pending_matches(page.context, selectors, session_factory, [job.pipeline_id for job in jobs])
        finally:
            page.close()
    return stored

def _analyze_new_candidate(context, key: str, source_url: str, profile: dict, settings: AdapterSettings, session) -> None:
    detail = context.new_page()
    try:
        detail.goto(source_url, wait_until="domcontentloaded", timeout=60000)
        detail.wait_for_timeout(2500)
        cv = detail.locator(".cv-main")
        if not cv.count():
            report = {"status": "UNCLEAR", "summary_fa": "جزئیات رزومه برای تحلیل در دسترس نبود."}
        elif not profile:
            # No requirements configured for this position: forward every
            # readable resume for human HR review instead of silently dropping it.
            report = {
                "status": MATCH_FOR_HR_REVIEW,
                "summary_fa": "الزامات این موقعیت تعریف نشده؛ رزومه بدون فیلتر هوش مصنوعی برای بررسی منابع انسانی ارسال شد.",
            }
        else:
            report = _analyze(cv.first.inner_text(), profile, settings)
        session.execute(text("""UPDATE e_estekhdam_applications SET analysis_status=:status,
          analysis_report=:report, analysis_updated_at=now() WHERE application_key=:key"""),
          {"status": report["status"], "report": json.dumps(report, ensure_ascii=False), "key": key})
        session.commit()
        log.info("e_estekhdam_analysis_completed key=%s status=%s", key, report["status"])
    except Exception as exc:
        session.execute(text("""UPDATE e_estekhdam_applications SET analysis_status='UNCLEAR',
          analysis_report=:report, analysis_updated_at=now() WHERE application_key=:key"""),
          {"report": json.dumps({"status": "UNCLEAR", "summary_fa": "تحلیل خودکار در دسترس نبود؛ بررسی انسانی لازم است."}, ensure_ascii=False), "key": key})
        session.commit()
        log.warning("e_estekhdam_analysis_unavailable key=%s error=%s", key, type(exc).__name__)
    finally:
        detail.close()
