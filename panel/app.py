"""Read-only HR viewing panel: company -> site -> job posting -> resumes.

This app never writes to the collector's tables and never drives a browser.
It only runs SELECT queries against the same shared database and, for
JobVision resumes only, serves the already-downloaded PDF files read-only.
"""
from __future__ import annotations

import hmac
import os
from datetime import timedelta

import psycopg
from psycopg.rows import dict_row
from flask import Flask, abort, redirect, render_template, request, send_from_directory, session, url_for

app = Flask(__name__)
app.secret_key = os.environ.get("PANEL_SECRET_KEY", "")
app.permanent_session_lifetime = timedelta(days=14)

# Display names of the three tenant companies. Replace each placeholder with the
# real company name for your deployment ("main", "saba", "borna" are only slugs).
COMPANIES = {
    "main": "[نام شرکت اول را اینجا بنویسید]",
    "saba": "[نام شرکت دوم را اینجا بنویسید]",
    "borna": "[نام شرکت سوم را اینجا بنویسید]",
}
SITES = {
    "jobvision": "جاب‌ویژن",
    "e-estekhdam": "ای‌استخدام",
    "divar": "دیوار",
}
# One icon letter per card; avoids depending on any external icon library.
COMPANY_ICON = {"main": "🟡", "saba": "🟣", "borna": "🟢"}
# Short label shown only under the icon on the home page; the full legal name
# still appears everywhere else (page titles, breadcrumbs).
COMPANY_CARD_LABEL: dict[str, str] = {}  # optional short label per slug, e.g. {"main": "ACME"}
SITE_ICON = {"jobvision": "🧑‍💼", "e-estekhdam": "📋", "divar": "🏠"}

JOBVISION_STATUS_LABEL = {
    "MATCH_FOR_HR_REVIEW": "منطبق",
    "NO_MATCH": "عدم تطابق",
    "UNCLEAR": "نامشخص",
    None: "در حال بررسی",
}
E_ESTEKHDAM_STATUS_LABEL = {
    "MATCH_FOR_HR_REVIEW": "منطبق",
    "NOT_MATCH": "عدم تطابق",
    "UNCLEAR": "نامشخص",
    None: "در حال بررسی",
}
DIVAR_STATE_LABEL = {
    "completed": "پاسخ داده شد",
    "pending": "در انتظار پاسخ",
    "reserved": "در حال ارسال",
    "manual_review": "نیاز به بررسی دستی",
    "baseline": "قدیمی (قبل از راه‌اندازی)",
}

STATUS_CLASS = {"MATCH_FOR_HR_REVIEW": "ok", "NO_MATCH": "no", "NOT_MATCH": "no", "UNCLEAR": "warn"}
DIVAR_STATE_CLASS = {"completed": "ok", "pending": "warn", "reserved": "info", "manual_review": "no"}

RESUME_FILES_ROOT = "/data/resumes"  # one read-only sub-folder per company, see docker-compose.yml

# Demo mode (PANEL_DEMO=1, see docker-compose.demo.yml): fictional companies and
# a banner, so the panel can be shown publicly with seeded fake data only.
DEMO = os.environ.get("PANEL_DEMO") == "1"
if DEMO:
    COMPANIES = {"alpha": "شرکت نمونه آلفا", "beta": "شرکت نمونه بتا", "gamma": "شرکت نمونه گاما"}
    COMPANY_ICON = {"alpha": "🔵", "beta": "🟠", "gamma": "🟢"}
    COMPANY_CARD_LABEL = {}


def _dsn() -> str:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    # The collector uses SQLAlchemy's "+psycopg" dialect suffix; plain psycopg
    # does not understand it.
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def query(sql: str, params: dict | None = None) -> list[dict]:
    with psycopg.connect(_dsn(), row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params or {})
            return cur.fetchall()


def _ensure_company_columns() -> None:
    """Add every column this panel reads that the collectors only add lazily.

    The collector containers also add these columns, but only once their own
    gated code path runs (e.g. Divar's only inside the Main container, only
    after a full successful cycle; e-estekhdam's resume path only once a
    candidate is actually matched). The panel must not depend on that timing,
    so it makes sure of its own columns here, once, at startup. A table that
    genuinely does not exist yet (nothing has ever written to it) is skipped,
    not an error; the relevant page just shows "nothing yet".
    """
    statements = [
        "ALTER TABLE resumes ADD COLUMN IF NOT EXISTS company TEXT",
        "ALTER TABLE resumes ADD COLUMN IF NOT EXISTS job_title TEXT",
        "ALTER TABLE e_estekhdam_applications ADD COLUMN IF NOT EXISTS company TEXT",
        "ALTER TABLE e_estekhdam_applications ADD COLUMN IF NOT EXISTS resume_relative_path TEXT",
        "ALTER TABLE divar_chat_conversations ADD COLUMN IF NOT EXISTS company TEXT",
    ]
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        for statement in statements:
            try:
                conn.execute(statement)
            except psycopg.errors.UndefinedTable:
                conn.rollback()


_ensure_company_columns()


def fmt(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else ""


@app.context_processor
def inject_demo():
    hint = None
    if DEMO:
        hint = f"{os.environ.get('PANEL_USERNAME', '')} / {os.environ.get('PANEL_PASSWORD', '')}"
    return {"demo": DEMO, "demo_login_hint": hint}


@app.before_request
def require_login():
    if request.path.startswith("/static/") or request.endpoint == "login":
        return None
    if not session.get("authed"):
        return redirect(url_for("login", next=request.path))
    return None


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        username = os.environ.get("PANEL_USERNAME", "")
        password = os.environ.get("PANEL_PASSWORD", "")
        given_user = request.form.get("username", "")
        given_pass = request.form.get("password", "")
        if (
            username and password
            and hmac.compare_digest(given_user, username)
            and hmac.compare_digest(given_pass, password)
        ):
            session.clear()
            session["authed"] = True
            session.permanent = True
            return redirect(request.form.get("next") or url_for("index"))
        error = "نام کاربری یا رمز عبور اشتباه است."
    return render_template("login.html", error=error, next=request.values.get("next", ""))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


def _company_or_404(company: str) -> str:
    if company not in COMPANIES:
        abort(404)
    return company


@app.route("/")
def index():
    stats = {slug: {"total": 0, "matched": 0} for slug in COMPANIES}
    try:
        for table, status_col, matched_value in (
            ("resumes", "filter_status", "MATCH_FOR_HR_REVIEW"),
            ("e_estekhdam_applications", "analysis_status", "MATCH_FOR_HR_REVIEW"),
        ):
            for row in query(
                f"SELECT company, count(*) AS total, "
                f"count(*) FILTER (WHERE {status_col} = %(m)s) AS matched "
                f"FROM {table} WHERE company IS NOT NULL GROUP BY company",
                {"m": matched_value},
            ):
                if row["company"] in stats:
                    stats[row["company"]]["total"] += row["total"]
                    stats[row["company"]]["matched"] += row["matched"]
    except psycopg.errors.UndefinedTable:
        pass  # nothing collected yet; cards simply show no numbers
    return render_template(
        "index.html", companies=COMPANIES, icons=COMPANY_ICON, card_labels=COMPANY_CARD_LABEL, stats=stats
    )


@app.route("/<company>/")
def sites(company: str):
    _company_or_404(company)
    counts = {
        "jobvision": query(
            "SELECT count(*) AS n FROM resumes WHERE company=%(c)s", {"c": company}
        )[0]["n"],
        "e-estekhdam": query(
            "SELECT count(*) AS n FROM e_estekhdam_applications WHERE company=%(c)s", {"c": company}
        )[0]["n"],
        "divar": query(
            "SELECT count(*) AS n FROM divar_chat_conversations WHERE company=%(c)s", {"c": company}
        )[0]["n"],
    }
    urls = {
        "jobvision": url_for("jobvision_postings", company=company),
        "e-estekhdam": url_for("e_estekhdam_postings", company=company),
        "divar": url_for("divar_conversations", company=company),
    }
    return render_template(
        "sites.html", company=company, company_label=COMPANIES[company],
        sites=SITES, icons=SITE_ICON, counts=counts, urls=urls,
    )


@app.route("/<company>/jobvision/")
def jobvision_postings(company: str):
    _company_or_404(company)
    rows = query(
        """
        SELECT job_post_id,
               COALESCE(NULLIF(job_title, ''), 'آگهی شماره ' || job_post_id) AS title,
               count(*) AS total,
               count(*) FILTER (WHERE filter_status = 'MATCH_FOR_HR_REVIEW') AS matched,
               max(discovered_at) AS last_seen
        FROM resumes
        WHERE company = %(c)s AND job_post_id IS NOT NULL
        GROUP BY job_post_id, job_title
        ORDER BY last_seen DESC NULLS LAST
        """,
        {"c": company},
    )
    for row in rows:
        row["last_seen"] = fmt(row["last_seen"])
        row["pct"] = round(100 * row["matched"] / row["total"]) if row["total"] else 0
        row["url"] = url_for("jobvision_resumes", company=company, job_post_id=row["job_post_id"])
    return render_template(
        "postings.html", company=company, company_label=COMPANIES[company],
        site_label=SITES["jobvision"], rows=rows, show_matched=True,
    )


@app.route("/<company>/jobvision/<int:job_post_id>/")
def jobvision_resumes(company: str, job_post_id: int):
    _company_or_404(company)
    rows = query(
        """
        SELECT id, candidate_name, filter_status, status, original_filename,
               relative_path, discovered_at
        FROM resumes
        WHERE company=%(c)s AND job_post_id=%(job)s
        ORDER BY discovered_at DESC
        """,
        {"c": company, "job": job_post_id},
    )
    for row in rows:
        row["discovered_at"] = fmt(row["discovered_at"])
        row["status_label"] = JOBVISION_STATUS_LABEL.get(row["filter_status"], row["filter_status"] or "—")
        row["status_class"] = STATUS_CLASS.get(row["filter_status"], "")
        row["download_url"] = (
            url_for("download_file", company=company, relpath=row["relative_path"])
            if row["relative_path"] else None
        )
    return render_template(
        "resumes.html", company=company, company_label=COMPANIES[company],
        site="jobvision", site_label=SITES["jobvision"], posting_label=f"آگهی شماره {job_post_id}",
        rows=rows, show_download=not DEMO,
    )


@app.route("/<company>/e-estekhdam/")
def e_estekhdam_postings(company: str):
    _company_or_404(company)
    rows = query(
        """
        SELECT pipeline_id, COALESCE(NULLIF(max(title), ''), pipeline_id) AS title,
               count(*) AS total, max(discovered_at) AS last_seen
        FROM e_estekhdam_applications
        WHERE company=%(c)s
        GROUP BY pipeline_id
        ORDER BY last_seen DESC NULLS LAST
        """,
        {"c": company},
    )
    for row in rows:
        row["last_seen"] = fmt(row["last_seen"])
        row["url"] = url_for("e_estekhdam_resumes", company=company, pipeline_id=row["pipeline_id"])
    return render_template(
        "postings.html", company=company, company_label=COMPANIES[company],
        site_label=SITES["e-estekhdam"], rows=rows, show_matched=False,
    )


@app.route("/<company>/e-estekhdam/<pipeline_id>/")
def e_estekhdam_resumes(company: str, pipeline_id: str):
    _company_or_404(company)
    rows = query(
        """
        SELECT application_key, candidate_name, location, analysis_status, discovered_at, resume_relative_path
        FROM e_estekhdam_applications
        WHERE company=%(c)s AND pipeline_id=%(p)s
        ORDER BY discovered_at DESC
        """,
        {"c": company, "p": pipeline_id},
    )
    for row in rows:
        row["discovered_at"] = fmt(row["discovered_at"])
        row["status_label"] = E_ESTEKHDAM_STATUS_LABEL.get(row["analysis_status"], row["analysis_status"] or "—")
        row["status_class"] = STATUS_CLASS.get(row["analysis_status"], "")
        row["download_url"] = (
            url_for("download_e_estekhdam_file", company=company, relpath=row["resume_relative_path"])
            if row["resume_relative_path"] else None
        )
    return render_template(
        "resumes.html", company=company, company_label=COMPANIES[company],
        site="e-estekhdam", site_label=SITES["e-estekhdam"], posting_label=f"آگهی {pipeline_id}",
        rows=rows, show_download=not DEMO,
    )


@app.route("/<company>/divar/")
def divar_conversations(company: str):
    _company_or_404(company)
    rows = query(
        """
        SELECT conversation_id, chat_url, state, first_seen_at, replied_at
        FROM divar_chat_conversations
        WHERE company=%(c)s
        ORDER BY first_seen_at DESC
        """,
        {"c": company},
    )
    for row in rows:
        row["first_seen_at"] = fmt(row["first_seen_at"])
        row["replied_at"] = fmt(row["replied_at"])
        row["state_label"] = DIVAR_STATE_LABEL.get(row["state"], row["state"])
        row["state_class"] = DIVAR_STATE_CLASS.get(row["state"], "")
    return render_template(
        "conversations.html", company=company, company_label=COMPANIES[company],
        site_label=SITES["divar"], rows=rows,
    )


@app.route("/files/<company>/<path:relpath>")
def download_file(company: str, relpath: str):
    _company_or_404(company)
    # Defense in depth beyond send_from_directory's own path-traversal guard:
    # only ever serve a path this company's own data actually recorded.
    found = query(
        "SELECT 1 FROM resumes WHERE company=%(c)s AND relative_path=%(p)s LIMIT 1",
        {"c": company, "p": relpath},
    )
    if not found:
        abort(404)
    return send_from_directory(os.path.join(RESUME_FILES_ROOT, company), relpath, as_attachment=True)


@app.route("/files/e-estekhdam/<company>/<path:relpath>")
def download_e_estekhdam_file(company: str, relpath: str):
    _company_or_404(company)
    # Only ever matched candidates have a file at all; see e_estekhdam.py.
    found = query(
        "SELECT 1 FROM e_estekhdam_applications WHERE company=%(c)s AND resume_relative_path=%(p)s LIMIT 1",
        {"c": company, "p": relpath},
    )
    if not found:
        abort(404)
    return send_from_directory(os.path.join(RESUME_FILES_ROOT, company), relpath, as_attachment=True)


@app.errorhandler(404)
def not_found(_exc):
    return render_template("404.html"), 404


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
