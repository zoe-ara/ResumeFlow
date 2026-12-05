"""Runtime settings for the deployed synchronous collector."""
from __future__ import annotations
import os
from pathlib import Path

def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}

class Settings:
    def __init__(self) -> None:
        get = os.getenv
        self.database_url = get("DATABASE_URL", "")
        self.browser_cdp_url = get("BROWSER_CDP_URL", "http://127.0.0.1:9222")
        self.inbox_url = get("JOBVISION_INBOX_URL", "https://jobvision.ir/employer")
        self.card_selector = get("RESUME_CARD_SELECTOR", "[data-resume-id]")
        self.link_selector = get("RESUME_LINK_SELECTOR", 'a[href*="resume"]')
        self.download_selector = get("DOWNLOAD_SELECTOR", 'a[href*="download"], button:has-text("دانلود")')
        self.next_selector = get("NEXT_PAGE_SELECTOR", "")
        self.poll_interval = max(60, int(get("POLL_INTERVAL_SECONDS", "300")))
        self.max_pages = max(1, int(get("MAX_PAGES_PER_POLL", "5")))
        self.download_timeout = max(1, int(get("DOWNLOAD_TIMEOUT_SECONDS", "45")))
        self.ai_provider = get("AI_PROVIDER", "rules")
        self.ai_base_url = get("AI_BASE_URL", "http://host.docker.internal:11434")
        self.ai_api_key = get("AI_API_KEY", "")
        self.ai_model = get("AI_MODEL", "qwen2.5:7b")
        self.labels = [x.strip() for x in get("PROFESSION_LABELS", "سایر").split(",") if x.strip()]
        self.resume_root = Path(get("RESUME_ROOT", "/data/resumes"))
        self.webhook_url = get("WEBHOOK_URL", "")
        self.webhook_secret = get("WEBHOOK_SECRET", "")
        self.webhook_max_attempts = max(1, int(get("WEBHOOK_MAX_ATTEMPTS", "8")))
        self.hr_full_resume_webhook_enabled = _bool("HR_FULL_RESUME_WEBHOOK_ENABLED")
        self.webhook_max_payload_bytes = max(1024, int(get("WEBHOOK_MAX_PAYLOAD_BYTES", "262144")))
        self.hr_filter_enabled = _bool("HR_FILTER_ENABLED")
        self.hr_filter_ollama_url = get("HR_FILTER_OLLAMA_URL", self.ai_base_url)
        self.hr_filter_ollama_model = get("HR_FILTER_OLLAMA_MODEL", self.ai_model)
        self.jobvision_application_status = get("JOBVISION_APPLICATION_STATUS", "")
        self.jobvision_application_sort_by = get("JOBVISION_APPLICATION_SORT_BY", "")
        # Temporary operator-controlled brake for one specific job post (e.g. a
        # high-volume position with no JobVision matching requirements set up
        # yet), without touching delivery for any other position.
        self.jobvision_excluded_job_post_ids = {
            int(x) for x in get("JOBVISION_EXCLUDED_JOB_POST_IDS", "").split(",") if x.strip().isdigit()
        }
        # Tags every row this container writes, so the read-only web panel can
        # separate the three companies even though they share one database.
        self.company_slug = (get("COMPANY_SLUG", "main").strip() or "main")
        self.log_level = get("LOG_LEVEL", "INFO").upper()
