from __future__ import annotations

import json
import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import Browser, Page, sync_playwright
from sqlalchemy import select

from .company_workflow import (
    CompanySettings,
    CompanyWorkflow,
    ResumeForDelivery,
    SqlAlchemyDeliveryStore,
    SyncPlaywrightCompanyGateway,
    candidate_name as extract_candidate_name,
)
from .classifier import Classification, classify, classify_rules
from .db import upsert_discovered
from .files import extract_text, route_file, sha256_file
from .jobvision_client import (
    JobRequirementCache,
    JobVisionClient,
    compact_filter_report,
    parse_application_url,
)
from .jobvision_filter import build_requirements, extract_candidate_facts, filter_resume_with_ollama
from .models import Resume
from .settings import Settings
from .webhook import send

log = logging.getLogger(__name__)
# A general listing page, not tied to any one job post, used only to observe
# an authenticated API request and to confirm the session is still logged in.
JOBS_LIST_URL = "https://employer.jobvision.ir/jobs?statusId=-1&keyword=&pageNumber=1&pageSize=10"


class Collector:
    def __init__(self, settings: Settings, session_factory):
        self.settings = settings
        self.session_factory = session_factory

    def run_once(self) -> int:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(self.settings.browser_cdp_url)
            page = self._page(browser)
            try:
                return self._scan(page)
            finally:
                page.close()

    @staticmethod
    def _page(browser: Browser) -> Page:
        # The noVNC user may keep an application-detail tab open.  A fresh,
        # automation-only tab avoids SPA state from that page contaminating a scan.
        return browser.contexts[0].new_page()

    def _authenticated_requirement_cache(self, page: Page) -> JobRequirementCache | None:
        if not self.settings.hr_filter_enabled:
            return None
        # Header capture reloads a page.  Do it in a temporary tab so that it
        # cannot disturb the SPA DOM used by the resume-card scanner.
        auth_page = page.context.new_page()
        try:
            auth_page.goto(JOBS_LIST_URL, wait_until="domcontentloaded", timeout=60000)
            auth_page.wait_for_timeout(5000)
            if "account.jobvision.ir" in auth_page.url or "connect/authorize" in auth_page.url:
                log.warning("JobVision session expired — landed on login page instead of the jobs list")
                return None
            return JobRequirementCache(JobVisionClient.from_authenticated_page(auth_page))
        except Exception as exc:
            # Downloading can still continue. Each affected resume becomes UNCLEAR,
            # never a false match or a JobVision state change.
            log.warning("HR filter API session unavailable: %s", type(exc).__name__)
            return None
        finally:
            auth_page.close()

    def _scan(self, page: Page) -> int:
        requirement_cache = self._authenticated_requirement_cache(page)
        if requirement_cache is None:
            return self._scan_via_cards(page)
        try:
            job_post_ids = requirement_cache.client.list_active_job_post_ids()
        except Exception as exc:
            log.warning("Could not list JobVision job posts: %s: %s", type(exc).__name__, exc)
            return self._scan_via_cards(page)
        if not job_post_ids:
            log.warning("jobvision_no_active_posts_discovered")
            return 0
        excluded = self.settings.jobvision_excluded_job_post_ids
        if excluded:
            before = len(job_post_ids)
            job_post_ids = [x for x in job_post_ids if x not in excluded]
            log.warning("jobvision_positions_excluded count=%s", before - len(job_post_ids))
        log.info("jobvision_positions_discovered count=%s", len(job_post_ids))
        processed = 0
        for job_post_id in job_post_ids:
            try:
                processed += self._scan_via_api(requirement_cache, job_post_id, page.context)
            except Exception as exc:
                # One failing job post must not block the others.
                log.warning("jobvision_job_scan_failed job=%s: %s: %s", job_post_id, type(exc).__name__, exc)
        return processed

    def _scan_via_cards(self, page: Page) -> int:
        """Fallback UI scrape, used only when the HR filter API session is unavailable."""
        if not self.settings.inbox_url:
            return 0
        page.goto(self.settings.inbox_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)

        if "account.jobvision.ir" in page.url or "connect/authorize" in page.url:
            raise RuntimeError(
                f"JobVision session expired — landed on login page instead of inbox: {page.url}"
            )

        processed = 0
        for _ in range(self.settings.max_pages):
            cards = page.locator(self.settings.card_selector)
            count = cards.count()
            log.info("Found %s resume cards at %s", count, page.url)
            for index in range(count):
                card = cards.nth(index)
                link = card.locator(self.settings.link_selector).first
                href = link.get_attribute("href")
                if not href:
                    continue
                source_url = urljoin(page.url, href)
                source_id = card.get_attribute("data-resume-id")
                name = (card.get_attribute("data-candidate-name") or card.inner_text().splitlines()[0]).strip()[:300]
                with self.session_factory() as session:
                    item = upsert_discovered(session, source_url, name, source_id, company=self.settings.company_slug)
                    if item.status == "complete":
                        continue
                    try:
                        self._process(page.context, item, session, None)
                        processed += 1
                    except Exception as exc:
                        log.exception("Failed resume %s", source_url)
                        item.status = "error"
                        item.error = str(exc)[:4000]
                        session.commit()
            if not self.settings.next_selector:
                break
            next_button = page.locator(self.settings.next_selector).first
            if next_button.count() == 0 or next_button.is_disabled():
                break
            next_button.click()
            page.wait_for_load_state("domcontentloaded")
        return processed

    def _scan_via_api(self, cache: JobRequirementCache, job_post_id: int, context) -> int:
        application_ids = cache.client.get_filtered_application_ids(
            job_post_id,
            # Unset settings are empty strings, which the API rejects with HTTP 400.
            status=int(self.settings.jobvision_application_status or 0),
            sort_by=int(self.settings.jobvision_application_sort_by or 0),
        )
        log.info("Found %s application IDs from JobVision API for job %s", len(application_ids), job_post_id)
        try:
            # Cached per job post for the duration of this run; shown in the
            # panel only, never used for delivery decisions.
            job_title = str(cache.for_job(job_post_id)[0].get("jobPostTitle") or "").strip()
        except Exception:
            job_title = ""
        processed = 0
        for application_id in application_ids:
            source_url = (
                f"https://employer.jobvision.ir/jobs/{job_post_id}/applications/"
                f"{application_id}/jobvision-profile"
            )
            with self.session_factory() as session:
                item = upsert_discovered(
                    session, source_url, f"application-{application_id}", str(application_id),
                    company=self.settings.company_slug, job_title=job_title,
                )
                if item.status == "complete":
                    continue
                try:
                    self._process(context, item, session, cache)
                    processed += 1
                except Exception as exc:
                    log.exception("Failed JobVision application %s", application_id)
                    item.status = "error"
                    item.error = str(exc)[:4000]
                    session.commit()
        return processed

    @staticmethod
    def _store_unclear_filter(item: Resume, reason: str) -> None:
        try:
            reference = parse_application_url(item.source_url)
            item.job_post_id = reference.job_post_id
            item.application_id = reference.application_id
        except ValueError:
            pass
        item.filter_status = "UNCLEAR"
        item.filter_report = json.dumps(
            {
                "status": "UNCLEAR",
                "matched_requirements": [],
                "unmatched_requirements": [],
                "unclear_requirements": [],
                "evidence": [reason],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        item.filter_updated_at = datetime.now(timezone.utc)

    def _apply_hr_filter(self, item: Resume, cache: JobRequirementCache | None) -> tuple[dict, str] | None:
        if not self.settings.hr_filter_enabled:
            return None
        if cache is None:
            self._store_unclear_filter(item, "نشست API جاب ویژن در دسترس نبود؛ بررسی انسانی لازم است.")
            return None
        try:
            reference = parse_application_url(item.source_url)
            header, matching_config = cache.for_job(reference.job_post_id)
            details = cache.client.get_application_details(reference.application_id)
            cv_detail = details.get("cvDetail")
            if not isinstance(cv_detail, dict):
                raise ValueError("missing structured cvDetail")
            result = filter_resume_with_ollama(
                job_title=str(header.get("jobPostTitle") or ""),
                requirements=build_requirements(matching_config),
                facts=extract_candidate_facts(cv_detail),
                base_url=self.settings.hr_filter_ollama_url,
                model=self.settings.hr_filter_ollama_model,
            )
            item.job_post_id = reference.job_post_id
            item.application_id = reference.application_id
            # Shown only in the panel/for HR; never used for the filter decision itself.
            real_name = extract_candidate_name(cv_detail)
            if real_name:
                item.candidate_name = real_name
            item.filter_status = result.status
            item.filter_report = compact_filter_report(result)
            item.filter_updated_at = datetime.now(timezone.utc)
            # Keep the complete API response only in memory until the signed,
            # internal webhook is sent.  It is not written to PostgreSQL.
            # Complete API data stays in memory and is never persisted.
            return (
                details,
                str(header.get("jobPostTitle") or "").strip(),
            ) if result.status == "MATCH_FOR_HR_REVIEW" else None
        except Exception as exc:
            log.warning("HR filter unavailable for resume %s: %s", item.id, type(exc).__name__)
            self._store_unclear_filter(item, "فیلتر خودکار در دسترس نبود؛ بررسی انسانی لازم است.")
            return None

    def _process(self, context, item: Resume, session, requirement_cache: JobRequirementCache | None) -> None:
        detail = context.new_page()
        temp_path: Path | None = None
        try:
            detail.goto(item.source_url, wait_until="domcontentloaded", timeout=60000)
            button = detail.locator(self.settings.download_selector).first
            with detail.expect_download(timeout=self.settings.download_timeout * 1000) as info:
                button.click()
            download = info.value
            suffix = Path(download.suggested_filename).suffix or ".pdf"
            with tempfile.NamedTemporaryFile(prefix="resume-", suffix=suffix, delete=False) as handle:
                temp_path = Path(handle.name)
            download.save_as(temp_path)
            digest = sha256_file(temp_path)
            duplicate = session.scalar(select(Resume).where(Resume.sha256 == digest, Resume.id != item.id))
            if duplicate:
                item.status = "duplicate"
                item.sha256 = None
                item.error = f"duplicate of resume {duplicate.id}"
                session.commit()
                temp_path.unlink(missing_ok=True)
                return
            text = extract_text(temp_path)
            if not text.strip():
                result = Classification("نیازمند-بررسی", "متن قابل استخراج نیست؛ احتمالاً فایل اسکن‌شده است")
            else:
                try:
                    result = classify(text, self.settings)
                except Exception as exc:
                    log.warning("AI classification failed; using local rules: %s", exc)
                    result = classify_rules(text, self.settings.labels)
                    result.reason = f"جایگزین محلی پس از خطای AI: {result.reason}"
            target = route_file(temp_path, Path(self.settings.resume_root), result.label, item.candidate_name, digest)
            temp_path = None
            item.sha256 = digest
            item.original_filename = download.suggested_filename
            item.profession = result.label
            item.classification_reason = result.reason
            item.relative_path = str(target.relative_to(self.settings.resume_root))
            item.status = "complete"
            item.error = None
            delivery_details = self._apply_hr_filter(item, requirement_cache)
            session.commit()

            # The webhook is strictly a notification for human HR review.
            # It does not make any change to the applicant in JobVision.
            if item.filter_status == "MATCH_FOR_HR_REVIEW":
                # No tab, reservation, or POST occurs while the send gate is closed.
                company_settings = CompanySettings.from_env()
                if (delivery_details is not None and company_settings.enabled
                        and company_settings.send_enabled
                        and (not company_settings.test_application_id
                             or str(item.application_id) == company_settings.test_application_id)):
                    application_details, job_title = delivery_details
                    company_page = context.new_page()
                    try:
                        gateway = SyncPlaywrightCompanyGateway(company_page, company_settings)
                        try:
                            zobin_ready = gateway.is_ready()
                        except Exception:
                            zobin_ready = False
                        if not zobin_ready:
                            # Not "complete", so the next cycle retries: an expired Zobin
                            # login must not use up this application's delivery.
                            log.warning("jobvision_delivery_paused_zobin_login_required application=%s",
                                        item.application_id)
                            item.status = "awaiting_zobin"
                            session.commit()
                            return
                        CompanyWorkflow(
                            company_settings,
                            SqlAlchemyDeliveryStore(session),
                            gateway,
                        ).dispatch(
                            item.filter_status,
                            ResumeForDelivery(
                                application_id=str(item.application_id),
                                job_title=job_title,
                                cv_detail=application_details.get("cvDetail"),
                                application_details=application_details,
                                ai_report=json.loads(item.filter_report or "{}"),
                                pdf_path=target,
                            ),
                        )
                    except Exception as exc:
                        # Never log CV/API data. Gateway uncertainty is changed
                        # to manual_review by CompanyWorkflow after reservation.
                        log.warning("Company workflow unavailable: %s", type(exc).__name__)
                    finally:
                        company_page.close()
                try:
                    item.webhook_attempts += 1
                    send(
                        item,
                        self.settings,
                        full_resume_details=delivery_details[0] if delivery_details else None,
                        pdf_path=target,
                    )
                    session.commit()
                except Exception as exc:
                    item.webhook_status = "retry"
                    item.error = f"webhook: {exc}"[:4000]
                    session.commit()
            else:
                item.webhook_status = "not_eligible"
                session.commit()
        finally:
            detail.close()
            if temp_path:
                temp_path.unlink(missing_ok=True)