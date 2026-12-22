#!/usr/bin/env python3
import fcntl
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
CONTAINER = "docker-ubuntu-novnc-ssh-tunnel-postgresql-collector-1"
# Company name used in the ticket title; set it via the COMPANY_NAME environment variable.
COMPANY_NAME_PLACEHOLDER = "[نام شرکت را اینجا بنویسید]"
COMPANY_NAME = os.environ.get("COMPANY_NAME", COMPANY_NAME_PLACEHOLDER)
MONTHS = (
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
)

def jalali(gy, gm, gd):
    offsets = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666 + 365 * gy + (gy2 + 3) // 4
        - (gy2 + 99) // 100 + (gy2 + 399) // 400
        + gd + offsets[gm - 1]
    )
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return jy, jm, jd

WORKER = r'''
import json
import os
import sys
import time
from playwright.sync_api import sync_playwright

TITLE = PAYLOAD["title"]

def load(page, url, selector):
    page.goto(url, wait_until="commit", timeout=60000)
    page.locator(selector).first.wait_for(state="attached", timeout=60000)


def ensure_note_before_routing(context, key, title, submit, allow_new_note):
    import re
    import unicodedata
    from urllib.parse import urlsplit

    def norm(text):
        text = unicodedata.normalize("NFKC", text)
        text = text.replace("ك", "ک").replace("ي", "ی")
        return re.sub(r"[\s\u200c\u200d]+", "", text)

    match = re.search(
        r"(فروردین|اردیبهشت|خرداد|تیر|مرداد|شهریور|مهر|آبان|آذر|دی|بهمن|اسفند)\s*ماه",
        title,
    )
    if not match or not re.fullmatch(r"SOP-\d+", key):
        raise RuntimeError("Cannot verify note month or issue key")

    month = match.group(1)
    note = (
        f"همکار گرامی، فرایند کارانه {month} ماه "
        "به‌صورت خودکار توسط مدل هوش مصنوعی ایجاد و جهت بررسی اولیه "
        "مدیریت مالی اداری ارجاع گردید."
    )

    p = context.new_page()
    try:
        load(p, BASE + "/secure/Dashboard.jspa", "body")

        dashboard_link = p.locator(
            "a[href='/browse/" + key + "']"
        )
        if dashboard_link.count() == 1:
            dashboard_link.click()
            p.locator("#comment_issue").wait_for(
                state="attached", timeout=60000
            )
        else:
            load(p, BASE + "/browse/" + key, "#comment_issue")

        if urlsplit(p.url).path.rstrip("/") != "/browse/" + key:
            raise RuntimeError("Note target issue mismatch")

        if norm(title) not in norm(p.title()):
            raise RuntimeError("Actual issue title does not match planned title")

        # Read existing page text before opening the editor.
        if norm(note) in norm(p.locator("body").inner_text()):
            return "already_present"

        if submit and not allow_new_note:
            raise RuntimeError(
                "Previous result is uncertain; verify the note before retrying"
            )

        p.locator("#comment_issue").click()
        editor = p.locator("textarea[name='comment']")
        editor.wait_for(state="visible", timeout=30000)
        form = editor.locator("xpath=ancestor::form[1]")

        if form.get_attribute("action") != "/secure/AddComment.jspa":
            raise RuntimeError("Unexpected comment form action")

        editor.fill(note)
        form.locator("select[name='commentLevel']").select_option(value="")

        if editor.input_value() != note:
            raise RuntimeError("Comment text verification failed")

        button = form.locator(
            "input[type='submit'][name='اضافه كردن ']"
        )
        if button.count() != 1:
            raise RuntimeError("Comment submit button is not unique")

        if not submit:
            print("NOTE_PREVIEW:", note, flush=True)
            return "preview"

        # Submit only once. Verify through a fresh page afterwards.
        button.click(no_wait_after=True)
        verify = context.new_page()
        try:
            for attempt in range(5):
                load(verify, BASE + "/browse/" + key, "#comment_issue")
                if norm(note) in norm(verify.locator("body").inner_text()):
                    print("NOTE_CONFIRMED:", key, flush=True)
                    return "confirmed"
                time.sleep(2)
        finally:
            verify.close()

        raise RuntimeError(
            "Note result is uncertain; inspect the issue before retrying"
        )
    finally:
        p.close()



def ensure_initial_finance_routing(context, key, title):
    import re
    from urllib.parse import urljoin, urlsplit, parse_qs

    def norm(value):
        value = value.replace("ك", "ک").replace("ي", "ی")
        return re.sub(r"[\s\u200c\u200d]+", "", value)

    destination = norm("تایید و بررسی اولیه مدیر مالی- اداری")
    expected_assignee = norm(
        "ادراکی مریم - مدیر مالی اداری پشتیبانی"
    )
    initial = norm("ثبت درخواست صدور چک")
    p = context.new_page()

    def read_issue():
        load(p, BASE + "/browse/" + key, "#issuedetails")
        if urlsplit(p.url).path.rstrip("/") != "/browse/" + key:
            raise RuntimeError("Routing issue URL mismatch")
        if norm(title) not in norm(p.title()):
            raise RuntimeError("Routing issue title mismatch")
        values = {}
        for row in p.locator("#issuedetails tr").all_inner_texts():
            parts = row.split(":", 1)
            if len(parts) == 2:
                values[norm(parts[0])] = norm(parts[1])
        return values

    def confirmed(values):
        return (
            values.get(norm("وضعیت")) == destination
            and values.get(norm("مجری")) == expected_assignee
        )

    try:
        values = read_issue()
        if confirmed(values):
            print("ROUTING_ALREADY_CONFIRMED:", key, flush=True)
            return

        if values.get(norm("وضعیت")) != initial:
            raise RuntimeError(
                "Unexpected workflow state; automatic transition blocked"
            )

        comment_href = p.locator("#comment_issue").get_attribute("href")
        ids = parse_qs(urlsplit(comment_href or "").query).get("id", [])
        if len(ids) != 1 or not ids[0].isdigit():
            raise RuntimeError("Cannot verify routing issue ID")

        links = p.locator("a[href]").evaluate_all("""elements =>
            elements.map(e => ({
                text: (e.textContent || '').trim(),
                href: e.getAttribute('href')
            })).filter(e => {
                const t = e.text.replace(/ك/g,'ک').replace(/ي/g,'ی')
                    .replace(/[\\s\\u200c]+/g,'');
                return t === 'ارسالجهتتاییداولیهمدیرمالی'
                    || t === 'ارسالجهتتأییداولیهمدیرمالی';
            })
        """)

        targets = {urljoin(BASE, item["href"]) for item in links}
        if len(targets) != 1:
            raise RuntimeError("Routing action is not unique")

        target_url = targets.pop()
        parsed = urlsplit(target_url)
        query = parse_qs(parsed.query)
        if (
            parsed.scheme != "http"
            or parsed.netloc != urlsplit(BASE).netloc
            or parsed.path != "/secure/WorkflowUIDispatcher.jspa"
            or query.get("id") != ids
            or query.get("action") != ["831"]
        ):
            raise RuntimeError("Routing action target mismatch")

        load(p, target_url, "select[name='customfield_11725']")
        current = urlsplit(p.url)
        if (
            current.scheme != "http"
            or current.netloc != urlsplit(BASE).netloc
            or current.path != "/secure/CommentAssignIssue!default.jspa"
            or parse_qs(current.query).get("id") != ids
            or parse_qs(current.query).get("action") != ["831"]
        ):
            raise RuntimeError("Routing form URL mismatch")

        field = p.locator("select[name='customfield_11725']")
        form = field.locator("xpath=ancestor::form[1]")
        if form.get_attribute("action") != "CommentAssignIssue.jspa":
            raise RuntimeError("Unexpected routing form action")

        field.select_option(value="تایید")
        if field.input_value() != "تایید":
            raise RuntimeError("Treasury approval verification failed")

        button = form.locator(
            "input[type='submit'][name='ارسال جهت تایید اولیه مدیر مالی']"
        )
        if button.count() != 1:
            raise RuntimeError("Routing submit button is not unique")

        # Submit once, then verify through a separate page.
        navigation_error = None
        try:
            with p.expect_navigation(
                wait_until="domcontentloaded", timeout=60000
            ):
                button.click(no_wait_after=True)
        except Exception as exc:
            navigation_error = type(exc).__name__

        verify = context.new_page()
        old_page = p
        p = verify
        try:
            for attempt in range(3):
                if confirmed(read_issue()):
                    print("ROUTING_CONFIRMED:", key, flush=True)
                    return
                time.sleep(2)
        finally:
            p.close()
            p = old_page

        raise RuntimeError(
            "Routing result uncertain; inspect issue before retrying. "
            + str(navigation_error or "")
        )
    finally:
        p.close()


def ensure_monthly_note(context, key, title, submit, allow_new_note):
    note_status = ensure_note_before_routing(
        context, key, title, submit, allow_new_note
    )
    if submit:
        ensure_initial_finance_routing(context, key, title)
    else:
        print("ROUTING_PREVIEW: initial finance approval", flush=True)
    return note_status


with sync_playwright() as pw:
    browser = pw.chromium.connect_over_cdp(
        os.getenv("BROWSER_CDP_URL", "http://127.0.0.1:9222"),
        timeout=30000,
    )
    if len(browser.contexts) != 1:
        raise RuntimeError("Expected exactly one browser context")

    context = browser.contexts[0]
    page = context.new_page()
    page.set_default_timeout(20000)
    page.set_default_navigation_timeout(60000)

    try:
        load(page, BASE + "/secure/ViewProfile.jspa", "body")
        rows = page.locator("tr").all_inner_texts()
        accounts = []
        for row in rows:
            normalized = row.replace("ك", "ک").replace("ي", "ی")
            parts = normalized.split(":", 1)
            if len(parts) == 2 and parts[0].strip() == "نام کاربری":
                accounts.append(parts[1].strip())

        if accounts != ["planning"]:
            raise RuntimeError("Browser account is not verified as planning")

        def parent_data():
            import re
            from urllib.parse import urlsplit, parse_qs

            audit = context.new_page()
            try:
                load(
                    audit,
                    BASE + "/browse/" + PARENT,
                    "#issuetable",
                )

                if urlsplit(audit.url).path.rstrip("/") != "/browse/" + PARENT:
                    raise RuntimeError("Parent page redirected unexpectedly")

                parent_link = audit.locator("#create_subtask")
                if parent_link.count() != 1:
                    raise RuntimeError("Cannot verify parent creation link")

                href = parent_link.get_attribute("href") or ""
                if parse_qs(urlsplit(href).query).get("parentIssueId") != [PARENT_ID]:
                    raise RuntimeError("Parent internal ID mismatch")

                snapshot = audit.locator("#issuetable").evaluate("""table => ({
                    rows: Array.from(table.rows)
                        .filter(r => /^issuerow\d+$/.test(r.id))
                        .map(r => ({
                            id: r.id,
                            links: r.cells.length > 1
                                ? Array.from(r.cells[1].querySelectorAll('a[href]'))
                                    .map(a => ({
                                        text: a.textContent.trim(),
                                        href: a.getAttribute('href')
                                    }))
                                : []
                        })),
                    paging: Array.from(table.querySelectorAll('a[href]'))
                        .some(a => /[?&](startAt|startIndex|pager\\/start)=/i
                            .test(a.getAttribute('href') || ''))
                })""")

                if snapshot["paging"]:
                    raise RuntimeError(
                        "Paginated subtask table detected; creation blocked"
                    )

                items = {}
                for row in snapshot["rows"]:
                    links = []
                    for link in row["links"]:
                        parsed = urlsplit(link["href"])
                        match = re.fullmatch(
                            r"/browse/(SOP-\d+)/?", parsed.path
                        )
                        if (
                            match and link["text"]
                            and (
                                not parsed.netloc
                                or parsed.netloc == urlsplit(BASE).netloc
                            )
                        ):
                            links.append((match.group(1), link["text"]))

                    if len(links) != 1:
                        raise RuntimeError(
                            "Cannot reliably read subtask row " + row["id"]
                        )

                    key, summary = links[0]
                    if key == PARENT or key in items:
                        raise RuntimeError("Unexpected duplicate or parent row")
                    items[key] = {"key": key, "summary": summary}

                return list(items.values())
            finally:
                audit.close()

        def existing():
            import re
            import unicodedata

            def normalized(value):
                value = unicodedata.normalize("NFKC", value)
                value = value.replace("ك", "ک").replace("ي", "ی")
                value = value.translate(str.maketrans(
                    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
                    "01234567890123456789",
                ))
                return re.sub(r"[\s\u200c\u200d]+", "", value)

            matches = [
                item for item in parent_data()
                if normalized(item["summary"]) == normalized(TITLE)
            ]
            if len(matches) > 1:
                raise RuntimeError(
                    "Multiple subtasks already have this monthly title"
                )
            return matches[0]["key"] if matches else None

        key = existing()
        if key:
            note_status = ensure_monthly_note(
                context, key, TITLE,
                submit=not PAYLOAD["check"],
                allow_new_note=(
                    PAYLOAD["allow_create"]
                    or PAYLOAD.get("complete_note", False)
                ),
            )
            print("RESULT_JSON:" + json.dumps({
                "status": "existing",
                "note_status": note_status,
                "key": key,
                "title": TITLE,
            }, ensure_ascii=False), flush=True)
        else:
            if PAYLOAD.get("complete_note", False):
                raise RuntimeError(
                    "Existing monthly issue not found; no new issue will be created"
                )
            if not PAYLOAD["check"] and not PAYLOAD["allow_create"]:
                raise RuntimeError(
                    "Previous result is uncertain; automatic resubmission blocked"
                )

            load(
                page,
                BASE + "/secure/CreateSubTaskIssue!default.jspa"
                "?parentIssueId=" + PARENT_ID,
                "select[name='issuetype']",
            )
            page.locator("select[name='issuetype']").select_option(value="236")
            page.locator(
                "input[type='submit'][name='بعدی>>']"
            ).click()

            form = page.locator(
                "form[action='CreateSubTaskIssueDetails.jspa']"
            )
            form.locator("input[name='summary']").wait_for(state="visible")
            form.locator("input[name='summary']").fill(TITLE)
            form.locator("select[name='priority']").select_option(value="1")

            if form.locator("input[name='summary']").input_value() != TITLE:
                raise RuntimeError("Title verification failed")
            if form.locator("select[name='priority']").input_value() != "1":
                raise RuntimeError("Priority verification failed")

            button = form.locator("input[type='submit'][name='ایجاد']")
            if button.count() != 1:
                raise RuntimeError("Final create button is not unique")

            if PAYLOAD["check"]:
                print("RESULT_JSON:" + json.dumps({
                    "status": "check_ok",
                    "account": "planning",
                    "parent": PARENT,
                    "type": "236",
                    "priority": "1",
                    "title": TITLE,
                }, ensure_ascii=False), flush=True)
            else:
                # Recheck immediately before the single submission.
                key = existing()
                if not key:
                    button.click(no_wait_after=True)
                    for attempt in range(5):
                        key = existing()
                        if key:
                            break
                        time.sleep(2)
                if not key:
                    raise RuntimeError(
                        "Submission result is uncertain; inspect Zobin manually"
                    )
                note_status = ensure_monthly_note(
                    context, key, TITLE, submit=True,
                    allow_new_note=PAYLOAD["allow_create"],
                )
                print("RESULT_JSON:" + json.dumps({
                    "status": "created_or_confirmed",
                    "note_status": note_status,
                    "key": key,
                    "title": TITLE,
                }, ensure_ascii=False), flush=True)
    finally:
        page.close()
'''

def main():
    check = "--check" in sys.argv
    now = datetime.now(ZoneInfo("Asia/Tehran"))
    jy, jm, jd = jalali(now.year, now.month, now.day)

    if not check and jd != 1 and "--complete-note" not in sys.argv:
        print("SKIPPED: today is not the first day of a Jalali month")
        return

    year, month = (jy - 1, 12) if jm == 1 else (jy, jm - 1)
    if COMPANY_NAME == COMPANY_NAME_PLACEHOLDER and not check:
        raise SystemExit("Set the COMPANY_NAME environment variable to your company's name first.")
    title = f"پرداخت کارانه ( حق السرویس ) {MONTHS[month - 1]} ماه سال 1405 پرسنل شرکت {COMPANY_NAME}"

    with (ROOT / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        state = ROOT / f"{year}-{month:02d}.json"
        allow_create = not state.exists()

        if state.exists():
            previous = json.loads(state.read_text(encoding="utf-8"))
            if (
                previous.get("status") == "confirmed" and not check
                and (
                    "--complete-note" not in sys.argv
                    or previous.get("note_completed") is True
                )
            ):
                print("ALREADY_CONFIRMED:", previous.get("key"))
                return

        if not check and allow_create:
            with state.open("x", encoding="utf-8") as handle:
                json.dump({
                    "status": "reserved",
                    "title": title,
                    "started_at": now.isoformat(),
                }, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())

        payload = {
            "title": title,
            "check": check,
            "allow_create": allow_create,
            "complete_note": "--complete-note" in sys.argv,
        }
        # Internal server address/ticket IDs come from the environment, never
        # hardcoded in this file, since the file is committed to the repo.
        base = os.environ["MONTHLY_BONUS_BASE_URL"]
        parent = os.environ["MONTHLY_BONUS_PARENT_KEY"]
        parent_id = os.environ["MONTHLY_BONUS_PARENT_ID"]
        prelude = (
            "BASE = " + repr(base) + "\n"
            "PARENT = " + repr(parent) + "\n"
            "PARENT_ID = " + repr(parent_id) + "\n"
        )
        source = prelude + "PAYLOAD = " + repr(payload) + "\n" + WORKER
        result = subprocess.run(
            ["docker", "exec", "-i", CONTAINER, "python", "-"],
            input=source,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=300,
        )
        print(result.stdout, end="", flush=True)
        if result.stderr:
            print(result.stderr, file=sys.stderr, end="")
        if result.returncode:
            raise RuntimeError(
                "Worker failed; any reservation is retained to prevent duplicates"
            )

        records = [
            json.loads(line[len("RESULT_JSON:"):])
            for line in result.stdout.splitlines()
            if line.startswith("RESULT_JSON:")
        ]
        if len(records) != 1:
            raise RuntimeError("No unique confirmed worker result")

        record = records[0]
        if not check:
            if not record.get("key"):
                raise RuntimeError("No confirmed issue key")
            temporary = state.with_suffix(".tmp")
            temporary.write_text(json.dumps({
                "status": "confirmed",
                "key": record["key"],
                "title": title,
                "confirmed_at": now.isoformat(),
                "note_completed": record.get("note_status") in ("confirmed", "already_present"),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, state)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("MONTHLY_BONUS_FAILED:", str(exc), file=sys.stderr)
        sys.exit(1)
