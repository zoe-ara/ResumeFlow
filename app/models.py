from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Resume(Base):
    __tablename__ = "resumes"
    __table_args__ = (UniqueConstraint("source_url", name="uq_resume_source_url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_url: Mapped[str] = mapped_column(Text)
    candidate_name: Mapped[str] = mapped_column(String(300), default="نامشخص")
    source_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    original_filename: Mapped[str | None] = mapped_column(String(500), nullable=True)
    relative_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    profession: Mapped[str | None] = mapped_column(String(200), nullable=True)
    classification_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(50), default="discovered")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    webhook_attempts: Mapped[int] = mapped_column(Integer, default=0)
    webhook_status: Mapped[str] = mapped_column(String(50), default="pending")

    # Which company's container wrote this row, and the job post's title at
    # the time it was last seen. Both are read by the panel app only; the
    # collector itself never filters on them.
    company: Mapped[str | None] = mapped_column(Text, nullable=True)
    job_title: Mapped[str | None] = mapped_column(Text, nullable=True)

    # These fields hold an evidence report for human HR review. They do not
    # represent a hiring score, ranking, or final employment decision.
    job_post_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    application_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    filter_status: Mapped[str | None] = mapped_column(String(50), nullable=True, index=True)
    filter_report: Mapped[str | None] = mapped_column(Text, nullable=True)
    filter_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    discovered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
