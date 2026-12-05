"""Opt-in, idempotent delivery of approved applications to the company system.

This module stores delivery metadata only. CV data, API responses, phone/email,
and AI report remain in process memory and are written only to the internal
issue comment after the explicit send gate is open.
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin

try:  # SQLAlchemy is already a collector dependency on the target server.
    from sqlalchemy import text
    from sqlalchemy.orm import Session
except ModuleNotFoundError:  # Keeps pure workflow tests runnable in a minimal environment.
    Session = Any

    def text(statement: str) -> str:
        return statement

MATCH = "MATCH_FOR_HR_REVIEW"
log = logging.getLogger(__name__)


class UnconfirmedCompanyResult(RuntimeError):
    """The POST may have succeeded, but its issue identity was not verified."""


@dataclass(frozen=True)
class CompanySettings:
    enabled: bool
    send_enabled: bool
    create_issue_url: str
    project_id: str
    issue_type_id: str
    priority_label: str
    requesting_unit_label: str
    comment_level_label: str
    test_application_id: str
    # Workflow action that hands a new issue to HR; blank leaves it with its creator.
    hr_action_id: str = ""

    @classmethod
    def from_env(cls) -> "CompanySettings":
        get = os.environ.get
        return cls(
            enabled=get("COMPANY_WORKFLOW_ENABLED", "false").lower() == "true",
            send_enabled=get("COMPANY_WORKFLOW_SEND_ENABLED", "false").lower() == "true",
            create_issue_url=get("COMPANY_CREATE_ISSUE_URL", ""),
            project_id=get("COMPANY_PROJECT_ID", ""),
            issue_type_id=get("COMPANY_ISSUE_TYPE_ID", ""),
            priority_label=get("COMPANY_PRIORITY_LABEL", "خیلی مهم"),
            requesting_unit_label=get("COMPANY_REQUESTING_UNIT_LABEL", "اداری"),
            comment_level_label=get("COMPANY_COMMENT_LEVEL_LABEL", "همه کاربران"),
            # When set, this is a strict allowlist for one controlled test only.
            test_application_id=get("COMPANY_WORKFLOW_TEST_APPLICATION_ID", "").strip(),
            hr_action_id=get("COMPANY_HR_ACTION_ID", "").strip(),
        )


@dataclass(frozen=True)
class ResumeForDelivery:
    application_id: str
    job_title: str
    cv_detail: Any
    application_details: Any
    ai_report: Any
    pdf_path: Path
    source_label: str = "جاب‌ویژن"
    source_url: str | None = None


@dataclass(frozen=True)
class ConfirmedIssue:
    issue_id: str
    issue_url: str


class DeliveryStore(Protocol):
    def reserve(self, application_id: str, reservation_id: str) -> bool: ...
    def complete(self, application_id: str, issue: ConfirmedIssue) -> None: ...
    def manual_review(self, application_id: str, reason: str) -> None: ...


class CompanyGateway(Protocol):
    def create_and_attach(self, *, summary: str, job_title: str, phone: str | None, comment: str, pdf_path: Path) -> ConfirmedIssue: ...


class SqlAlchemyDeliveryStore:
    """Commits each state transition before/after the external browser action."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def reserve(self, application_id: str, reservation_id: str) -> bool:
        result = self.session.execute(text("""INSERT INTO company_workflow_deliveries
            (application_id, state, reservation_id, created_at, updated_at)
            VALUES (:application_id, 'reserved', CAST(:reservation_id AS uuid), now(), now())
            ON CONFLICT (application_id) DO NOTHING RETURNING application_id"""),
            {"application_id": application_id, "reservation_id": reservation_id})
        reserved = result.scalar_one_or_none() is not None
        self.session.commit()  # Must complete before CreateIssueDetails.jspa POST.
        return reserved

    def complete(self, application_id: str, issue: ConfirmedIssue) -> None:
        self.session.execute(text("""UPDATE company_workflow_deliveries
            SET state='completed', issue_id=:issue_id, issue_url=:issue_url,
                failure_code=NULL, updated_at=now()
            WHERE application_id=:application_id AND state='reserved'"""),
            {"application_id": application_id, "issue_id": issue.issue_id, "issue_url": issue.issue_url})
        self.session.commit()

    def manual_review(self, application_id: str, reason: str) -> None:
        safe_reason = re.sub(r"[^a-z0-9_:-]", "_", reason.lower())[:80] or "unknown_result"
        self.session.execute(text("""UPDATE company_workflow_deliveries
            SET state='manual_review', failure_code=:reason, updated_at=now()
            WHERE application_id=:application_id AND state='reserved'"""),
            {"application_id": application_id, "reason": safe_reason})
        self.session.commit()


def _as_mapping(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _find_first(value: Any, names: set[str]) -> str | None:
    value = _as_mapping(value)
    if isinstance(value, dict):
        for key, item in value.items():
            if key.casefold() in names and isinstance(item, (str, int, float)):
                candidate = str(item).strip()
                if candidate:
                    return candidate
        for item in value.values():
            found = _find_first(item, names)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_first(item, names)
            if found:
                return found
    return None


def candidate_name(cv_detail: Any) -> str | None:
    first = _find_first(cv_detail, {"firstname", "first_name", "نام"})
    last = _find_first(cv_detail, {"lastname", "last_name", "family", "surname", "نام خانوادگی"})
    full = _find_first(cv_detail, {"fullname", "full_name", "نام کامل"})
    return " ".join(x for x in (first, last) if x).strip() or full


def candidate_phone(cv_detail: Any) -> str | None:
    return _find_first(cv_detail, {"mobile", "mobilephone", "phone", "telephone", "cellphone", "شماره موبایل", "تلفن"})


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _title(value: Any) -> str:
    if isinstance(value, dict):
        return _clean(
            value.get("title")
            or value.get("titleFa")
            or value.get("fullName")
            or value.get("name")
        )
    return _clean(value)


def _add(lines: list[str], label: str, value: Any) -> None:
    value = _clean(value)
    if value:
        lines.append(f"{label}: {value}")


def _education_lines(items: Any) -> list[str]:
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        parts = [
            _title(item.get("educationLevel")),
            _title(item.get("educationField")),
            _clean(item.get("universityName")),
        ]
        dates = " تا ".join(
            value for value in (
                _clean(item.get("startYear")),
                "در حال تحصیل" if item.get("isStillStudying")
                else _clean(item.get("finishYear")),
            ) if value
        )
        if dates:
            parts.append(dates)
        if item.get("gpa") is not None:
            parts.append(f"معدل {item['gpa']}")
        text = " | ".join(part for part in parts if part)
        if text:
            result.append(text)
    return result


def _work_lines(items: Any) -> list[str]:
    result = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        parts = [
            _clean(item.get("companyTitle")),
            _clean(item.get("roleTitle")),
            _title(item.get("jobCategory")),
            _clean(item.get("dateRange") or item.get("duration")),
            _title(item.get("city")),
        ]
        text = " | ".join(part for part in parts if part)
        description = _clean(item.get("description"))
        if description:
            text = f"{text}\n  شرح: {description}" if text else description
        if text:
            result.append(text)
    return result


def _software_lines(items: Any) -> list[str]:
    result = []
    for item in items or []:
        if isinstance(item, dict):
            text = " | ".join(part for part in (
                _title(item.get("software")),
                _title(item.get("skillLevel")),
            ) if part)
            if text:
                result.append(text)
    return result


def _language_lines(items: Any) -> list[str]:
    result = []
    for item in items or []:
        if isinstance(item, dict):
            text = " | ".join(part for part in (
                _title(item.get("language")),
                _title(item.get("skillLevel")),
            ) if part)
            if text:
                result.append(text)
    return result


def _course_lines(items: Any) -> list[str]:
    result = []
    for item in items or []:
        if isinstance(item, dict):
            text = " | ".join(part for part in (
                _clean(item.get("title"))
                or _title(item.get("course")),
                _title(item.get("educationalInstitute")),
                _clean(item.get("year")),
                _clean(item.get("duration")),
                "دارای گواهی" if item.get("hasCertificate") else "",
            ) if part)
            if text:
                result.append(text)
    return result


def _bullet_section(lines: list[str], heading: str, values: list[str]) -> None:
    if values:
        lines.extend(("", f"{heading}:"))
        lines.extend(f"• {value}" for value in values)


def complete_comment(resume: ResumeForDelivery, name: str | None, phone: str | None) -> str:
    cv = _as_mapping(resume.cv_detail)
    cv = cv if isinstance(cv, dict) else {}
    basic = cv.get("basicInfo") if isinstance(cv.get("basicInfo"), dict) else {}
    contact = cv.get("contactData") if isinstance(cv.get("contactData"), dict) else {}
    details = _as_mapping(resume.application_details)
    details = details if isinstance(details, dict) else {}

    lines = [
        "ثبت خودکار رزومه برای بررسی منابع انسانی",
        "",
        "مشخصات متقاضی:",
    ]
    _add(lines, "نام و نام خانوادگی", name or basic.get("fullName"))
    _add(lines, "شماره همراه", phone or contact.get("mobileNumber"))
    _add(lines, "ایمیل", contact.get("email"))
    _add(lines, "تلفن ثابت", contact.get("phoneNumber"))
    _add(lines, "آدرس", contact.get("address"))
    _add(lines, "جنسیت", _title(basic.get("gender")))
    _add(lines, "سن", basic.get("age"))
    _add(lines, "وضعیت تأهل", _title(basic.get("maritalStatus")))
    _add(lines, "وضعیت نظام وظیفه", _title(basic.get("militaryServiceStatus")))
    _add(lines, "استان محل سکونت", _title(basic.get("residenceProvince")))
    _add(lines, "شهر محل سکونت", _title(basic.get("residenceCity")))
    _add(lines, "منطقه محل سکونت", _title(basic.get("residenceRegion")))
    _add(lines, "حقوق درخواستی", _title(basic.get("requestedSalaryRange")))
    _add(lines, "مجموع سابقه کار", cv.get("totalWorkExperience"))
    _add(lines, "فرصت شغلی", resume.job_title)
    _add(lines, f"منبع رزومه", resume.source_label)
    _add(lines, f"شناسه درخواست {resume.source_label}", resume.application_id)
    _add(lines, "نشانی منبع", resume.source_url)
    _add(lines, "تاریخ درخواست", details.get("appliedAt"))
    _add(lines, "نام فایل رزومه", resume.pdf_path.name)

    _bullet_section(lines, "تحصیلات", _education_lines(cv.get("listOfEducations")))
    _bullet_section(lines, "سوابق شغلی", _work_lines(cv.get("listOfWorkExperiences")))
    _bullet_section(lines, "مهارت‌های نرم‌افزاری", _software_lines(cv.get("listOfSoftwareSkills")))
    _bullet_section(lines, "مهارت‌های زبانی", _language_lines(cv.get("listOfLanguageSkills")))
    _bullet_section(lines, "دوره‌ها و گواهی‌ها", _course_lines(cv.get("listOfCourses")))

    introduction = (
        _clean(basic.get("aboutMe"))
        or _clean(cv.get("aboutMe"))
        or _clean(details.get("coverLetter"))
    )
    if introduction:
        lines.extend(("", "متن معرفی متقاضی:", introduction))

    report = _as_mapping(resume.ai_report)
    if isinstance(report, dict):
        _add(lines, "نتیجه تحلیل اولیه", report.get("summary_fa"))
        _bullet_section(lines, "شواهد تطابق", [str(x) for x in report.get("matched", []) if str(x).strip()])
        _bullet_section(lines, "موارد نیازمند بررسی", [str(x) for x in report.get("missing", []) if str(x).strip()])

    lines.extend((
        "",
        "جمع‌بندی بررسی اولیه:",
        "این رزومه به‌صورت خودکار برای بررسی و تصمیم‌گیری نهایی منابع انسانی ارسال شده است.",
        "فایل PDF رزومه به همین کار پیوست شده است.",
    ))
    return "\n".join(lines)


class CompanyWorkflow:
    def __init__(self, settings: CompanySettings, store: DeliveryStore, gateway: CompanyGateway) -> None:
        self.settings, self.store, self.gateway = settings, store, gateway

    def dispatch(self, verdict: str, resume: ResumeForDelivery) -> str:
        if verdict != MATCH:
            return "skipped_non_match"
        if not self.settings.enabled:
            return "disabled"
        if not self.settings.send_enabled:
            return "ready_but_send_gate_closed"
        if (self.settings.test_application_id
                and resume.application_id != self.settings.test_application_id):
            return "skipped_not_test_application"
        if not self.store.reserve(resume.application_id, str(uuid.uuid4())):
            return "already_reserved_or_delivered"
        if not resume.pdf_path.is_file():
            self.store.manual_review(resume.application_id, "pdf_missing")
            return "manual_review_pdf_missing"
        name, phone = candidate_name(resume.cv_detail), candidate_phone(resume.cv_detail)
        if not name:
            self.store.manual_review(resume.application_id, "candidate_name_missing")
            return "manual_review_candidate_name_missing"
        try:
            issue = self.gateway.create_and_attach(summary=f"{name} - درخواست {resume.application_id}",
                job_title=resume.job_title, phone=phone, comment=complete_comment(resume, name, phone), pdf_path=resume.pdf_path)
        except UnconfirmedCompanyResult as exc:
            log.warning("company_delivery_unconfirmed application=%s reason=%s", resume.application_id, exc)
            self.store.manual_review(resume.application_id, "unconfirmed_company_result")
            return "manual_review_unconfirmed_company_result"
        except Exception as exc:
            # Only the headline and the awaited locator: neither carries applicant data.
            lines = str(exc).splitlines()
            reason = lines[:1] + [line.strip() for line in lines if "waiting for locator" in line][:1]
            if lines and lines[0].startswith("Locator.click"):
                # A click log describes only the button's state, never filled values.
                reason += [line.strip() for line in lines[-8:]]
            log.warning("company_delivery_failed application=%s error=%s reason=%s",
                        resume.application_id, type(exc).__name__, reason)
            self.store.manual_review(resume.application_id, "company_delivery_exception")
            return "manual_review_company_delivery_exception"
        self.store.complete(resume.application_id, issue)
        return "completed"


class SyncPlaywrightCompanyGateway:
    """Uses a new tab in the existing manually-authorized Chromium context only."""

    def __init__(self, page: Any, settings: CompanySettings) -> None:
        self.page, self.settings = page, settings

    def _select_label(self, selector: str, label: str) -> None:
        self.page.locator(selector).select_option(label=label)

    def _set_known_form_value(self, name: str, value: str) -> None:
        select = self.page.locator(f"select[name='{name}']")
        if select.count():
            select.select_option(value=value)
        else:
            self.page.locator(f"input[name='{name}']").fill(value)

    def is_ready(self) -> bool:
        """False when the create form is unavailable, e.g. the Zobin login expired."""
        self.page.goto(self.settings.create_issue_url, wait_until="domcontentloaded")
        return self.page.locator("select[name='pid']").count() > 0

    def create_and_attach(self, *, summary: str, job_title: str, phone: str | None, comment: str, pdf_path: Path) -> ConfirmedIssue:
        self.page.goto(self.settings.create_issue_url, wait_until="domcontentloaded")

        self.page.locator("select[name='pid']").select_option(
            value=self.settings.project_id
        )
        # CreateIssue!default.jspa shows project and issue type together; other
        # entry pages ask for them one after the other.
        if not self.page.locator("select[name='issuetype']").count():
            with self.page.expect_navigation(wait_until="domcontentloaded"):
                self.page.locator("input[type='submit']").click()

        self.page.locator("select[name='issuetype']").select_option(
            value=self.settings.issue_type_id
        )
        with self.page.expect_navigation(wait_until="domcontentloaded"):
            self.page.locator("input[type='submit']").click()
        self.page.locator("input[name='summary']").fill(summary)
        self._select_label("select[name='priority']", self.settings.priority_label)
        self._select_label("select[name='customfield_10090']", self.settings.requesting_unit_label)
        self.page.locator("input[name='customfield_11121']").fill(job_title)
        if phone:
            self.page.locator("input[name='customfield_10063']").fill(phone)
        with self.page.expect_navigation(wait_until="domcontentloaded", timeout=120000):
            self.page.locator("input[name='Create'], button[name='Create']").click(timeout=120000)
        issue_url = self.page.url
        issue_match = re.search(r"/browse/([^/?#]+)", issue_url)
        if not issue_match:
            raise UnconfirmedCompanyResult("create did not produce a verifiable issue key")
        issue_id = issue_match.group(1)

        attach_href = self.page.locator(
            "a[href*='AttachFile!default.jspa']"
        ).get_attribute("href")
        if not attach_href:
            raise UnconfirmedCompanyResult("created issue has no attachment link")

        attach_url = urljoin(issue_url, attach_href)
        attachment_match = re.search(r"[?&]id=(\d+)", attach_url)
        if not attachment_match:
            raise UnconfirmedCompanyResult("attachment link has no internal id")
        attachment_id = attachment_match.group(1)

        self.page.goto(attach_url, wait_until="domcontentloaded")
        self.page.locator("input[name='filename.1']").set_input_files(str(pdf_path))
        self.page.locator("textarea[name='comment']").fill(comment)
        self._select_label("select[name='commentLevel']", self.settings.comment_level_label)
        self.page.locator("input[name='id']").evaluate("(element, value) => element.value = value", attachment_id)
        with self.page.expect_navigation(wait_until="domcontentloaded"):
            self.page.locator("input[value='تایید پیوست'], input[name='attach'], button[type='submit']").click()
        attachment_text = self.page.locator("body").inner_text()
        if pdf_path.name not in attachment_text:
            raise UnconfirmedCompanyResult("attachment was not visible after submission")
        if self.settings.hr_action_id:
            self._send_to_hr(issue_url)
        return ConfirmedIssue(issue_id=issue_id, issue_url=issue_url)

    def _send_to_hr(self, issue_url: str) -> None:
        action = f"a[href*='WorkflowUIDispatcher.jspa'][href$='action={self.settings.hr_action_id}']"
        self.page.goto(issue_url, wait_until="domcontentloaded")
        if not self.page.locator(action).count():
            raise UnconfirmedCompanyResult("created issue has no HR hand-over action")
        with self.page.expect_navigation(wait_until="domcontentloaded"):
            self.page.locator(action).first.click()
        with self.page.expect_navigation(wait_until="domcontentloaded"):
            self.page.locator("input[type='submit']").click()
        self.page.goto(issue_url, wait_until="domcontentloaded")
        if self.page.locator(action).count():
            raise UnconfirmedCompanyResult("issue was not handed over to HR")
