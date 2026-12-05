"""Zobin two-step workflow. Call submit() only after explicit user approval."""
import os
import re
from pathlib import Path
from urllib.parse import urljoin

class SubmissionBlocked(PermissionError):
    pass

def _allowed(plan):
    if os.getenv("ZOBIN_SEND_ENABLED", "false").lower() != "true":
        raise SubmissionBlocked("ZOBIN_SEND_ENABLED is false")
    if os.getenv("ZOBIN_REAL_SUBMISSION_APPROVED", "false").lower() != "true":
        raise SubmissionBlocked("explicit user approval is absent")
    if not plan.get("resume_id") or not Path(plan["pdf_path"]).is_file():
        raise SubmissionBlocked("verified test resume PDF is required")

def _select(page, name, label):
    field = page.locator("select[name='" + name + "']").first
    if not field.count():
        raise RuntimeError("missing Zobin field: " + name)
    field.select_option(label=label)

def submit(page, plan):
    """Creates one Zobin work item, verifies its ID, then attaches its PDF."""
    _allowed(plan)

    # Step 1: Create work -> امور داخلی / فرآیند جذب نیرو -> Next
    start = os.environ["ZOBIN_CREATE_START_URL"]
    page.goto(start, wait_until="domcontentloaded")
    _select(page, "pid", "امور داخلی")
    _select(page, "issuetype", "فرآیند جذب نیرو")
    page.locator("input[type='submit'], button[type='submit']").first.click()
    page.wait_for_load_state("domcontentloaded")

    # Step 2: candidate work details. The unit is taken from the Jobinja mapping.
    candidate = plan["candidate_name"]
    page.locator("input[name='summary']").fill("استخدامی - " + candidate)
    _select(page, "priority", "خیلی مهم")
    _select(page, "customfield_10090", plan["zobin_unit"])
    page.locator("input[name='customfield_11121']").fill(plan["source_job_title"])

    # This is the first real write: do not reach it before the two gates above are true.
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.locator("input[name='Create'], button[name='Create']").click()

    found = re.search(r"(?:[?&]id=|/browse/[^/]+-)(\d+)", page.url)
    if not found:
        raise RuntimeError("Zobin did not return a verifiable work ID")
    work_id = found.group(1)

    # Attachment occurs only after the created work ID is verified.
    page.goto(urljoin(page.url, "/secure/AttachFile!default.jspa?id=" + work_id), wait_until="domcontentloaded")
    page.locator("input[name='filename.1']").set_input_files(plan["pdf_path"])
    page.locator("input[name='id']").fill(work_id)
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.locator("input[value='تایید پیوست'], input[name='attach'], button[type='submit']").click()
    if work_id not in page.url:
        raise RuntimeError("PDF attachment result was not verifiable")
    return page.url


def open_existing_attachment_form(page, base_url, issue_key):
    """Open an existing issue's attachment form without uploading anything."""
    import re
    from urllib.parse import urljoin, urlsplit, parse_qs, quote

    issue_key = issue_key.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*-\d+", issue_key):
        raise ValueError("Invalid Zobin issue key")

    base_url = base_url.rstrip("/") + "/"
    origin = urlsplit(base_url)
    if origin.scheme not in ("http", "https") or not origin.netloc:
        raise ValueError("Invalid Zobin base URL")

    issue_url = urljoin(base_url, "browse/" + quote(issue_key))
    response = page.goto(issue_url, wait_until="domcontentloaded")

    if response is not None and response.status >= 400:
        raise RuntimeError(f"Issue page returned HTTP {response.status}")

    current = urlsplit(page.url)
    expected = urlsplit(issue_url)
    if (
        (current.scheme, current.netloc)
        != (origin.scheme, origin.netloc)
        or current.path.rstrip("/") != expected.path.rstrip("/")
    ):
        raise RuntimeError(
            "Issue page was not opened; check login and access permissions"
        )

    links = page.locator("a[href*='AttachFile!default.jspa']")
    links.first.wait_for(state="attached", timeout=15000)
    targets = set()

    for index in range(links.count()):
        href = links.nth(index).get_attribute("href")
        if not href:
            continue

        candidate = urljoin(page.url, href)
        parsed = urlsplit(candidate)
        ids = parse_qs(parsed.query).get("id", [])

        if (
            (parsed.scheme, parsed.netloc)
            == (origin.scheme, origin.netloc)
            and parsed.path.endswith("/secure/AttachFile!default.jspa")
            and len(ids) == 1
            and ids[0].isdigit()
        ):
            targets.add(ids[0])

    if len(targets) != 1:
        raise RuntimeError(
            "Could not identify one unambiguous attachment target"
        )

    internal_id = targets.pop()
    attachment_url = urljoin(
        base_url,
        "secure/AttachFile!default.jspa?id=" + internal_id,
    )

    response = page.goto(
        attachment_url, wait_until="domcontentloaded"
    )
    if response is not None and response.status >= 400:
        raise RuntimeError(
            f"Attachment form returned HTTP {response.status}"
        )

    current = urlsplit(page.url)
    if (
        (current.scheme, current.netloc)
        != (origin.scheme, origin.netloc)
    ):
        raise RuntimeError("Attachment form redirected to another origin")

    page.locator("input[name='filename.1']").wait_for(
        state="attached", timeout=15000
    )

    id_fields = page.locator("input[name='id']")
    if id_fields.count() != 1:
        raise RuntimeError("Attachment form has no unique internal ID")

    if id_fields.input_value() != internal_id:
        raise RuntimeError(
            "Attachment form ID does not match the issue attachment link"
        )

    return {
        "issue_key": issue_key,
        "internal_id": internal_id,
        "issue_url": issue_url,
        "attachment_url": page.url,
        "status": "attachment_form_ready",
    }
