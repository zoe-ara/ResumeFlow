from __future__ import annotations

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from .models import Base, Resume
from .settings import Settings


def _migrate_resume_schema(engine) -> None:
    """Apply only additive PostgreSQL changes for databases created before HR filtering."""
    if engine.dialect.name != "postgresql":
        return
    columns = {
        "job_post_id": "INTEGER",
        "application_id": "INTEGER",
        "filter_status": "VARCHAR(50)",
        "filter_report": "TEXT",
        "filter_updated_at": "TIMESTAMP WITH TIME ZONE",
        # Which company's container wrote this row, and the job post's title at
        # the time it was last seen. Both are read by the panel app only; the
        # collector itself never filters on them.
        "company": "TEXT",
        "job_title": "TEXT",
    }
    with engine.begin() as connection:
        for name, ddl in columns.items():
            connection.execute(text(f"ALTER TABLE resumes ADD COLUMN IF NOT EXISTS {name} {ddl}"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_resumes_job_post_id ON resumes (job_post_id)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_resumes_application_id ON resumes (application_id)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_resumes_filter_status ON resumes (filter_status)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_resumes_company ON resumes (company)"))


def make_db(settings: Settings):
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    _migrate_resume_schema(engine)
    return engine, sessionmaker(engine, expire_on_commit=False)


def upsert_discovered(
    session: Session,
    source_url: str,
    name: str,
    source_id: str | None,
    company: str | None = None,
    job_title: str | None = None,
) -> Resume:
    item = session.query(Resume).filter(Resume.source_url == source_url).one_or_none()
    if item is None:
        item = Resume(
            source_url=source_url, candidate_name=name or "نامشخص", source_id=source_id,
            company=company, job_title=job_title or None,
        )
        session.add(item)
    else:
        item.candidate_name = name or item.candidate_name
        item.source_id = source_id or item.source_id
        # Every live cycle revisits every known application, so this also
        # backfills the tag on rows written before the panel existed.
        item.company = company or item.company
        item.job_title = job_title or item.job_title
    session.commit()
    return item
