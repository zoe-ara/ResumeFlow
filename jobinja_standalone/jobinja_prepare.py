#!/usr/bin/env python3
"""Prepare one Jobinja PDF for Zobin; never submits or uploads to Zobin."""
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent

def stop(message):
    raise RuntimeError(message)

def approved_jobs():
    rows = json.loads((ROOT / "verified_jobs.json").read_text(encoding="utf-8"))
    keys = {"job_id", "job_url", "title", "unit_key"}
    if not isinstance(rows, list) or not 1 <= len(rows) <= 5:
        stop("verified_jobs.json must contain from one to five approved Jobinja ads")
    if any(not isinstance(x, dict) or set(x) != keys or not all(isinstance(x[k], str) and x[k] for k in keys) for x in rows):
        stop("each ad needs job_id, job_url, title, unit_key")
    if len({x["job_id"] for x in rows}) != 5:
        stop("approved job IDs must be unique")
    return rows

def prepare():
    if os.getenv("ZOBIN_SEND_ENABLED", "false").lower() != "false" or os.getenv("ZOBIN_REAL_SUBMISSION_APPROVED", "false").lower() != "false":
        stop("prepare-only mode requires both Zobin gates to stay false")
    resume_id = os.getenv("ZOBIN_TEST_RESUME_ID", "").strip()
    if not resume_id:
        stop("set ZOBIN_TEST_RESUME_ID first")
    units = json.loads(os.getenv("ZOBIN_UNIT_MAP_JSON", "{}"))
    if not isinstance(units, dict):
        stop("ZOBIN_UNIT_MAP_JSON must be a JSON object")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(os.getenv("BROWSER_CDP_URL", "http://127.0.0.1:9222"))
        if not browser.contexts:
            stop("no manually authenticated Jobinja browser context")
        context = browser.contexts[0]
        for job in approved_jobs():
            page = context.new_page()
            try:
                page.goto(job["job_url"], wait_until="domcontentloaded", timeout=60000)
                cards = page.locator(os.getenv("JOBINJA_CANDIDATE_SELECTOR", "[data-resume-id]"))
                for i in range(cards.count()):
                    card = cards.nth(i)
                    if card.get_attribute(os.getenv("JOBINJA_CANDIDATE_ID_ATTRIBUTE", "data-resume-id")) != resume_id:
                        continue
                    candidate_name = (card.get_attribute(os.getenv("JOBINJA_CANDIDATE_NAME_ATTRIBUTE", "data-candidate-name")) or card.inner_text().splitlines()[0]).strip()
                    if not candidate_name:
                        stop("test resume has no candidate name")
                    href = card.locator(os.getenv("JOBINJA_CANDIDATE_LINK_SELECTOR", "a[href]")).first.get_attribute("href")
                    if not href:
                        stop("test resume has no detail link")
                    detail = context.new_page()
                    try:
                        detail.goto(urljoin(page.url, href), wait_until="domcontentloaded", timeout=60000)
                        with detail.expect_download(timeout=45000) as event:
                            detail.locator(os.getenv("JOBINJA_PDF_DOWNLOAD_SELECTOR")).first.click()
                        pdf_dir = ROOT / "data" / "resumes"
                        pdf_dir.mkdir(parents=True, exist_ok=True)
                        pdf = pdf_dir / ("jobinja-" + resume_id + ".pdf")
                        event.value.save_as(pdf)
                    finally:
                        detail.close()
                    unit = units.get(job["unit_key"])
                    if not isinstance(unit, str) or not unit.strip():
                        stop("missing exact Zobin unit mapping for " + job["unit_key"])
                    plan = {
                        "status": "prepared_no_submission",
                        "resume_id": resume_id,
                        "candidate_name": candidate_name,
                        "source_job_id": job["job_id"],
                        "source_job_title": job["title"],
                        "zobin_unit": unit,
                        "priority": os.getenv("ZOBIN_PRIORITY_LABEL", "خیلی مهم"),
                        "pdf_path": str(pdf),
                        "attachment_planned": True,
                        "submit_permitted": False,
                        "generated_at": datetime.now(timezone.utc).isoformat()
                    }
                    out = ROOT / "data" / "plans"
                    out.mkdir(parents=True, exist_ok=True)
                    target = out / ("zobin-test-" + resume_id + ".json")
                    target.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
                    return target
            finally:
                page.close()
    stop("test resume was not found in the five approved ads")

if __name__ == "__main__":
    try:
        print(prepare())
    except Exception as exc:
        print("PREPARATION_BLOCKED: " + str(exc), file=sys.stderr)
        sys.exit(1)
