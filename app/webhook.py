from __future__ import annotations

import hashlib
import hmac
import json
import time
from base64 import b64encode
from pathlib import Path

import requests

from .models import Resume
from .settings import Settings


REVIEWABLE_FILTER_STATUSES = {"MATCH_FOR_HR_REVIEW", "UNCLEAR"}


def send(
    resume: Resume,
    settings: Settings,
    full_resume_details: dict | None = None,
    pdf_path: Path | None = None,
) -> None:
    """Notify an internal HR endpoint only; this never updates JobVision."""
    if resume.filter_status not in REVIEWABLE_FILTER_STATUSES:
        resume.webhook_status = "not_eligible"
        return
    if not settings.webhook_url:
        resume.webhook_status = "disabled"
        return
    payload: dict[str, object] = {
        "event": "resume.hr_review_ready",
        "id": resume.id,
        "candidate_name": resume.candidate_name,
        "job_post_id": resume.job_post_id,
        "application_id": resume.application_id,
        "filter_status": resume.filter_status,
        "filter_report": json.loads(resume.filter_report or "{}"),
        "profession": resume.profession,
        "sha256": resume.sha256,
        "relative_path": resume.relative_path,
        "source_url": resume.source_url,
    }
    if settings.hr_full_resume_webhook_enabled:
        if full_resume_details is None or pdf_path is None:
            raise ValueError("full resume data is unavailable for the HR webhook")
        payload["jobvision_resume_details"] = full_resume_details
        payload["resume_pdf"] = {
            "filename": resume.original_filename or pdf_path.name,
            "content_type": "application/pdf",
            "base64": b64encode(pdf_path.read_bytes()).decode("ascii"),
        }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(body) > settings.webhook_max_payload_bytes:
        raise ValueError("webhook payload exceeds WEBHOOK_MAX_PAYLOAD_BYTES")
    timestamp = str(int(time.time()))
    signature = hmac.new(
        settings.webhook_secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    response = requests.post(
        settings.webhook_url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Resume-Timestamp": timestamp,
            "X-Resume-Signature": f"sha256={signature}",
        },
        timeout=20,
    )
    response.raise_for_status()
    resume.webhook_status = "sent"
