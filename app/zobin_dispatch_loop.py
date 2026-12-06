"""Independent, retrying Zobin delivery loop for the main company's e-estekhdam matches."""
from __future__ import annotations
import logging
import os
import threading
import time
from urllib.parse import urlparse

import yaml
from playwright.sync_api import sync_playwright
from sqlalchemy import text

from .company_workflow import CompanySettings, SyncPlaywrightCompanyGateway
from .e_estekhdam import AdapterSettings, _dispatch_pending_matches, _pending_matches

log = logging.getLogger(__name__)
BASE_INTERVAL_SECONDS = 180
MAX_BACKOFF_SECONDS = 600
ALERT_REMINDER_SECONDS = 1800
STARTUP_DELAY_SECONDS = 60


LOGIN_FAILURE_LIMIT = 3
_login_state = {"failures": 0}


def _try_login(page, create_issue_url: str) -> str:
    """Sign in with the dedicated Zobin account. The credentials are read here
    only, typed only into Zobin's own login form, and never logged or reused.
    Returns a short non-sensitive reason code for diagnostics."""
    username = os.environ.get("ZOBIN_LOGIN_USERNAME", "").strip()
    password = os.environ.get("ZOBIN_LOGIN_PASSWORD", "")
    if not username or not password:
        return "no_credentials"
    parsed = urlparse(create_issue_url)
    page.goto(f"{parsed.scheme}://{parsed.netloc}/secure/Dashboard.jspa", wait_until="domcontentloaded")
    if urlparse(page.url).netloc != parsed.netloc:
        return "host_mismatch"
    user_field = page.locator("input[name='os_username']")
    password_field = page.locator("input[name='os_password']")
    if not user_field.count() or not password_field.count():
        return f"no_login_form path={urlparse(page.url).path}"
    user_field.fill(username)
    password_field.fill(password)
    remember = page.locator("input[name='os_cookie']")
    if remember.count() and not remember.first.is_checked():
        remember.first.check()
    with page.expect_navigation(wait_until="domcontentloaded", timeout=60000):
        page.locator("#login-form-submit, input[name='login'], #login").first.click()
    return f"submitted path={urlparse(page.url).path}"


def _company_ids(session_factory, company_slug: str) -> list[str]:
    with session_factory() as session:
        return [row[0] for row in session.execute(
            text("SELECT DISTINCT pipeline_id FROM e_estekhdam_applications WHERE company=:company"),
            {"company": company_slug}).all()]


def _pending_count(session_factory, company_slug: str) -> int:
    auto = os.environ.get("E_ESTEKHDAM_ZOBIN_AUTO_SEND_ENABLED", "false").lower() == "true"
    cutoff = os.environ.get("E_ESTEKHDAM_ZOBIN_AUTO_SEND_AFTER", "").strip() if auto else None
    ids = _company_ids(session_factory, company_slug)
    if not ids:
        return 0
    with session_factory() as session:
        return len(_pending_matches(session, ids, cutoff))


def _tick(session_factory, settings: AdapterSettings) -> str:
    """One delivery attempt. Returns idle, login_required or attempted."""
    pending = _pending_count(session_factory, settings.company_slug)
    if not pending:
        return "idle"
    selectors = yaml.safe_load(settings.selectors_file.read_text(encoding="utf-8"))
    company_settings = CompanySettings.from_env()
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(settings.cdp_url)
        context = browser.contexts[0]
        probe = context.new_page()
        try:
            gateway = SyncPlaywrightCompanyGateway(probe, company_settings)
            ready = gateway.is_ready()
            if ready:
                _login_state["failures"] = 0
            elif _login_state["failures"] < LOGIN_FAILURE_LIMIT:
                reason = "not_run"
                try:
                    reason = _try_login(probe, company_settings.create_issue_url)
                except Exception as exc:
                    reason = f"error={type(exc).__name__}"
                ready = gateway.is_ready()
                if ready:
                    _login_state["failures"] = 0
                    log.info("e_estekhdam_zobin_auto_login_succeeded")
                else:
                    _login_state["failures"] += 1
                    log.warning("e_estekhdam_zobin_auto_login_failed failures=%s/%s reason=%s", _login_state["failures"], LOGIN_FAILURE_LIMIT, reason)
            if not ready:
                log.warning("e_estekhdam_delivery_paused_zobin_login_required pending=%s", pending)
                return "login_required"
        finally:
            probe.close()
        _dispatch_pending_matches(context, selectors, session_factory, _company_ids(session_factory, settings.company_slug))
    return "attempted"


def _loop(session_factory, settings: AdapterSettings) -> None:
    time.sleep(STARTUP_DELAY_SECONDS)
    delay = BASE_INTERVAL_SECONDS
    outage_started: float | None = None
    last_alert = 0.0
    while True:
        try:
            status = _tick(session_factory, settings)
        except Exception as exc:
            log.warning("e_estekhdam_dispatch_loop_error error=%s", type(exc).__name__)
            status = "error"
        now = time.monotonic()
        if status == "login_required":
            if outage_started is None:
                outage_started = now
                last_alert = now
                log.error("e_estekhdam_ALERT_zobin_login_lost: log in to Zobin through noVNC; matches are kept and will be sent automatically afterwards")
            elif now - last_alert >= ALERT_REMINDER_SECONDS:
                last_alert = now
                log.error("e_estekhdam_ALERT_zobin_login_still_lost minutes=%s", int((now - outage_started) / 60))
        elif status != "error" and outage_started is not None:
            outage_started = None
            log.info("e_estekhdam_zobin_login_restored")
        delay = min(delay * 2, MAX_BACKOFF_SECONDS) if status in {"login_required", "error"} else BASE_INTERVAL_SECONDS
        time.sleep(delay)


def start_dispatch_thread(session_factory) -> bool:
    settings = AdapterSettings.from_env()
    if not settings.enabled or settings.company_slug != "main":
        return False
    threading.Thread(target=_loop, args=(session_factory, settings), name="e-estekhdam-dispatch", daemon=True).start()
    log.info("e_estekhdam_dispatch_loop_started interval=%ss", BASE_INTERVAL_SECONDS)
    return True
