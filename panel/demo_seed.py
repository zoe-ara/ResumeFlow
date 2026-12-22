"""Seed the panel's database with entirely fictional data for the public demo.

Only runs when PANEL_DEMO=1. Creates just the three tables the read-only panel
queries (minimal columns, IF NOT EXISTS) and inserts rows only into tables that
are still empty, so it can never overwrite or duplicate existing data. Names are
random combinations from generic lists; any resemblance to real people is
coincidental. No phone numbers, e-mails or resume files are generated.
"""
from __future__ import annotations

import os
import random
import sys
from datetime import datetime, timedelta, timezone

import psycopg

if os.environ.get("PANEL_DEMO") != "1":
    sys.exit("demo_seed.py refuses to run unless PANEL_DEMO=1")

DSN = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
rng = random.Random(2026)
NOW = datetime.now(timezone.utc)

FIRST = ["آرمان", "سارا", "مهدی", "نگار", "پویا", "الهام", "کیان", "مینا", "بهنام", "ندا",
         "رضا", "شیرین", "امید", "پرستو", "حامد", "یاسمن", "سینا", "مریم", "آرش", "نازنین"]
LAST = ["احمدی", "کریمی", "رحیمی", "حسینی", "موسوی", "صادقی", "نوری", "فرهادی", "جعفری", "قاسمی",
        "بهرامی", "سلیمی", "رستمی", "اکبری", "طاهری", "شریفی", "عابدی", "امینی", "زارعی", "پارسا"]
CITIES = ["تهران", "اصفهان", "شیراز", "مشهد", "تبریز", "کرج", "اهواز", "قم", "رشت", "یزد"]

JOBVISION_TITLES = [
    "برنامه‌نویس ارشد پایتون", "تحلیلگر داده", "کارشناس منابع انسانی", "حسابدار ارشد",
    "کارشناس بازرگانی", "مدیر محصول", "طراح رابط کاربری", "کارشناس پشتیبانی فنی",
]
ESTEKHDAM_TITLES = [
    "انباردار", "کارشناس تحقیق و توسعه", "حسابدار صنعتی", "کارشناس خرید",
    "کارشناس کنترل کیفیت", "برنامه‌نویس وب",
]
DIVAR_STATES = ["completed"] * 12 + ["pending"] * 3 + ["reserved"] + ["manual_review"] * 2 + ["baseline"] * 4

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS resumes (
        id SERIAL PRIMARY KEY, candidate_name TEXT, filter_status TEXT, status TEXT,
        original_filename TEXT, relative_path TEXT, discovered_at TIMESTAMPTZ,
        job_post_id INTEGER, job_title TEXT, company TEXT)""",
    """CREATE TABLE IF NOT EXISTS e_estekhdam_applications (
        application_key TEXT PRIMARY KEY, candidate_name TEXT, location TEXT,
        analysis_status TEXT, discovered_at TIMESTAMPTZ, resume_relative_path TEXT,
        pipeline_id TEXT, title TEXT, company TEXT)""",
    """CREATE TABLE IF NOT EXISTS divar_chat_conversations (
        conversation_id TEXT PRIMARY KEY, chat_url TEXT, state TEXT,
        first_seen_at TIMESTAMPTZ, replied_at TIMESTAMPTZ, company TEXT)""",
]


def name() -> str:
    return f"{rng.choice(FIRST)} {rng.choice(LAST)}"


def when(days: int = 30) -> datetime:
    return NOW - timedelta(minutes=rng.randint(0, days * 24 * 60))


def weighted(options: list[tuple[str | None, int]]) -> str | None:
    return rng.choices([o for o, _ in options], weights=[w for _, w in options])[0]


def is_empty(conn: psycopg.Connection, table: str) -> bool:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def main() -> None:
    companies = ["alpha", "beta", "gamma"]
    with psycopg.connect(DSN, autocommit=False) as conn:
        for ddl in SCHEMA:
            conn.execute(ddl)

        if is_empty(conn, "resumes"):
            job_id = 9_000_000
            for company in companies:
                for title in rng.sample(JOBVISION_TITLES, 5):
                    job_id += 1
                    for _ in range(rng.randint(8, 30)):
                        status = weighted([("MATCH_FOR_HR_REVIEW", 25), ("NO_MATCH", 50), ("UNCLEAR", 15), (None, 10)])
                        conn.execute(
                            "INSERT INTO resumes (candidate_name, filter_status, status, discovered_at,"
                            " job_post_id, job_title, company) VALUES (%s,%s,'discovered',%s,%s,%s,%s)",
                            (name(), status, when(), job_id, title, company),
                        )

        if is_empty(conn, "e_estekhdam_applications"):
            pipeline = 8_000_000
            for company in companies:
                for title in rng.sample(ESTEKHDAM_TITLES, 4):
                    pipeline += 1
                    for i in range(rng.randint(6, 25)):
                        status = weighted([("MATCH_FOR_HR_REVIEW", 25), ("NOT_MATCH", 50), ("UNCLEAR", 15), (None, 10)])
                        conn.execute(
                            "INSERT INTO e_estekhdam_applications (application_key, candidate_name, location,"
                            " analysis_status, discovered_at, pipeline_id, title, company)"
                            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                            (f"demo-{pipeline}-{i}", name(), rng.choice(CITIES), status, when(), str(pipeline), title, company),
                        )

        if is_empty(conn, "divar_chat_conversations"):
            for company in companies:
                for i in range(rng.randint(15, 25)):
                    state = rng.choice(DIVAR_STATES)
                    seen = when()
                    replied = seen + timedelta(minutes=rng.randint(2, 90)) if state == "completed" else None
                    conn.execute(
                        "INSERT INTO divar_chat_conversations (conversation_id, chat_url, state,"
                        " first_seen_at, replied_at, company) VALUES (%s,%s,%s,%s,%s,%s)",
                        (f"demo-{company}-{i}", f"https://example.com/demo-chat/{company}/{i}", state, seen, replied, company),
                    )
        conn.commit()
    print("demo data ready")


if __name__ == "__main__":
    main()
