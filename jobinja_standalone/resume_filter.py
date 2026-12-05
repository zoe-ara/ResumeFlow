#!/usr/bin/env python3
"""Evidence-only resume review. Never rejects, ranks, or submits candidates."""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

PERSONAL_DATA_EXCLUDED = ["gender", "age", "marital_status", "photo", "address", "phone", "email", "military_status"]

def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    return re.sub(r"\s+", " ", value).strip()

def extract_pdf_text(path: Path) -> str:
    from pypdf import PdfReader
    return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def review(pdf: Path, job_id: str, config: dict) -> dict:
    if job_id not in config:
        raise ValueError(f"unknown approved job id: {job_id}")
    text = normalize(extract_pdf_text(pdf))
    job = config[job_id]
    criteria = []
    for criterion in job["criteria"]:
        matched = [term for term in criterion["terms"] if normalize(term) in text]
        criteria.append({
            "id": criterion["id"],
            "label": criterion["label"],
            "evidence_found": bool(matched),
            "matched_terms": matched
        })
    evidence_count = sum(item["evidence_found"] for item in criteria)
    unverified = [item["id"] for item in criteria if not item["evidence_found"]]
    if evidence_count == len(criteria):
        queue = "priority_hr_review"
        queue_reason = "All job-specific evidence checks have matches; human review remains required."
    elif evidence_count == 0:
        queue = "incomplete_for_role"
        queue_reason = "No evidence was found for the job-specific checks; retain for audit and optional human review."
    else:
        queue = "secondary_review"
        queue_reason = "Some job-specific evidence exists, but one or more checks need human review."

    return {
        "status": "needs_human_review",
        "decision": "No automatic accept, reject, ranking, or submission.",
        "review_queue": queue,
        "queue_reason": queue_reason,
        "unverified_criteria": unverified,
        "job_id": job_id,
        "job_title": job["title"],
        "pdf_sha256": sha256(pdf),
        "criteria": criteria,
        "human_review_items": job["human_review"],
        "personal_data_excluded": PERSONAL_DATA_EXCLUDED,
        "generated_at": datetime.now(timezone.utc).isoformat()
    }

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--pdf", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--config", default="job_filters.json", type=Path)
    args = parser.parse_args()
    if not args.pdf.is_file() or args.pdf.suffix.lower() != ".pdf":
        raise SystemExit("A readable PDF is required.")
    config = json.loads(args.config.read_text(encoding="utf-8"))
    report = review(args.pdf, args.job_id, config)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(args.output)

if __name__ == "__main__":
    main()
