from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
import time
from base64 import b64decode
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SECRET = os.environ.get("WEBHOOK_SECRET", "")
EVENT_DIR = Path(os.getenv("WEBHOOK_EVENT_DIR", "/data/events"))
MAX_AGE_SECONDS = int(os.getenv("WEBHOOK_MAX_AGE_SECONDS", "300"))
MAX_BODY_BYTES = int(os.getenv("WEBHOOK_MAX_BODY_BYTES", "25000000"))
ALLOWED_STATUSES = {"MATCH_FOR_HR_REVIEW", "UNCLEAR"}


def valid_signature(timestamp: str, body: bytes, supplied: str) -> bool:
    digest = hmac.new(SECRET.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied, f"sha256={digest}")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        pass  # Do not log candidate data or signed bodies.

    def reply(self, status: HTTPStatus, data: dict[str, object]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.reply(HTTPStatus.OK if self.path == "/healthz" else HTTPStatus.NOT_FOUND, {"ok": self.path == "/healthz"})

    def do_POST(self) -> None:
        if self.path != "/resume-events" or not SECRET:
            self.reply(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= MAX_BODY_BYTES:
            self.reply(HTTPStatus.BAD_REQUEST, {"error": "invalid_body"})
            return
        body = self.rfile.read(size)
        timestamp = self.headers.get("X-Resume-Timestamp", "")
        signature = self.headers.get("X-Resume-Signature", "")
        try:
            fresh = abs(int(time.time()) - int(timestamp)) <= MAX_AGE_SECONDS
        except ValueError:
            fresh = False
        if not fresh or not valid_signature(timestamp, body, signature):
            self.reply(HTTPStatus.UNAUTHORIZED, {"error": "invalid_signature"})
            return
        try:
            event = json.loads(body)
        except json.JSONDecodeError:
            self.reply(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return
        application_id = event.get("application_id") if isinstance(event, dict) else None
        if event.get("event") != "resume.hr_review_ready" or event.get("filter_status") not in ALLOWED_STATUSES or not isinstance(application_id, int):
            self.reply(HTTPStatus.BAD_REQUEST, {"error": "unsupported_event"})
            return
        attachment = event.get("resume_pdf")
        if not isinstance(attachment, dict) or not isinstance(attachment.get("base64"), str):
            self.reply(HTTPStatus.BAD_REQUEST, {"error": "missing_resume_pdf"})
            return
        try:
            pdf = b64decode(attachment["base64"], validate=True)
        except ValueError:
            self.reply(HTTPStatus.BAD_REQUEST, {"error": "invalid_resume_pdf"})
            return
        EVENT_DIR.mkdir(parents=True, exist_ok=True)
        resume_dir = EVENT_DIR / "resumes"
        resume_dir.mkdir(exist_ok=True)
        (resume_dir / f"application-{application_id}.pdf").write_bytes(pdf)
        # Avoid storing the PDF a second time as Base64 in the event JSON.
        event["resume_pdf"] = {
            "filename": attachment.get("filename"),
            "content_type": attachment.get("content_type", "application/pdf"),
            "stored_path": f"resumes/application-{application_id}.pdf",
        }
        destination = EVENT_DIR / f"application-{application_id}.json"
        with tempfile.NamedTemporaryFile("wb", dir=EVENT_DIR, delete=False) as handle:
            handle.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode())
            temp_path = Path(handle.name)
        temp_path.replace(destination)
        self.reply(HTTPStatus.ACCEPTED, {"accepted": True, "application_id": application_id})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
