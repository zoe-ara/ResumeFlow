from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any

from playwright.sync_api import BrowserContext, Page


API_BASE = "https://employerapi.jobvision.ir/api/v1.0"
_SOURCE_URL = re.compile(r"/jobs/(?P<job_id>\d+)/applications/(?P<application_id>\d+)(?:/|$)")
_SAFE_AUTH_HEADERS = {"authorization", "x-requested-with", "x-xsrf-token"}


class JobVisionClientError(RuntimeError):
    pass


class JobVisionAuthenticationError(JobVisionClientError):
    pass


@dataclass(frozen=True)
class ApplicationReference:
    job_post_id: int
    application_id: int


def parse_application_url(source_url: str) -> ApplicationReference:
    match = _SOURCE_URL.search(source_url)
    if not match:
        raise ValueError("Not a supported JobVision application URL")
    return ApplicationReference(
        job_post_id=int(match.group("job_id")),
        application_id=int(match.group("application_id")),
    )


class JobVisionClient:
    """Read-only API client backed by an already-authenticated Playwright context.

    It never writes credentials to disk, logs, the database, or webhook payloads.
    A short-lived authorization header is observed from the browser's own API
    request, then used only in this process with the context's shared cookies.
    """

    def __init__(self, context: BrowserContext, headers: dict[str, str] | None = None):
        self.context = context
        self._headers = headers or {}

    @classmethod
    def from_authenticated_page(cls, page: Page, wait_ms: int = 5000) -> "JobVisionClient":
        captured: dict[str, str] = {}

        def observe(request) -> None:
            if "employerapi.jobvision.ir/api/" not in request.url:
                return
            # `all_headers` is read in-memory. Do not print it.
            headers = request.all_headers()
            for name, value in headers.items():
                if name.lower() in _SAFE_AUTH_HEADERS and value:
                    captured[name] = value

        page.on("request", observe)
        try:
            # This is a read-only refresh of the currently authenticated view.
            page.reload(wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(wait_ms)
        finally:
            page.remove_listener("request", observe)

        if not captured:
            raise JobVisionAuthenticationError(
                "No authenticated JobVision API request was observed. "
                "Open an applications page in the noVNC browser and try again."
            )
        return cls(page.context, captured)

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        query = "&".join(f"{key}={value}" for key, value in params.items() if value is not None)
        url = f"{API_BASE}/{path}?{query}" if query else f"{API_BASE}/{path}"
        response = self.context.request.get(url, headers=self._headers, timeout=60000)
        if response.status in {401, 403}:
            raise JobVisionAuthenticationError("JobVision session is no longer authorized; sign in again through noVNC.")
        if not response.ok:
            raise JobVisionClientError(f"JobVision API returned HTTP {response.status} for {path}")
        try:
            payload = response.json()
        except Exception as exc:
            raise JobVisionClientError(f"JobVision API response was not JSON for {path}") from exc
        if not isinstance(payload, dict):
            raise JobVisionClientError(f"Unexpected JobVision API response for {path}")
        if payload.get("isSuccess") is False:
            raise JobVisionClientError(str(payload.get("message") or f"JobVision API rejected {path}"))
        data = payload.get("data")
        return data if isinstance(data, dict) else payload

    def _post(self, path: str, payload: dict[str, Any]) -> Any:
        response = self.context.request.post(
            f"{API_BASE}/{path}", data=payload, headers=self._headers, timeout=60000
        )
        if response.status in {401, 403}:
            raise JobVisionAuthenticationError("JobVision session is no longer authorized; sign in again through noVNC.")
        if not response.ok:
            raise JobVisionClientError(f"JobVision API returned HTTP {response.status} for {path}")
        try:
            body = response.json()
        except Exception as exc:
            raise JobVisionClientError(f"JobVision API response was not JSON for {path}") from exc
        if not isinstance(body, dict) or body.get("isSuccess") is False:
            raise JobVisionClientError(str((body or {}).get("message") or f"JobVision API rejected {path}"))
        return body.get("data")

    def get_job_header_data(self, job_post_id: int) -> dict[str, Any]:
        return self._get("jobpost/GetJobHeaderData", {"jobPostId": job_post_id})

    def get_matching_config(self, job_post_id: int) -> dict[str, Any]:
        return self._get("JobPost/GetJobPostMatchingConfigs", {"jobPostId": job_post_id})

    def get_application_details(self, application_id: int, cvlang: str = "1") -> dict[str, Any]:
        return self._get(
            "JobPostApplication/GetApplicationDetails2",
            {"applicationId": application_id, "cvlang": cvlang},
        )

    def list_job_posts(self, status_id: int = -1, page_size: int = 10, max_pages: int = 50) -> list[dict[str, Any]]:
        # page_size matches the value the employer web app itself uses; a much
        # larger page_size was rejected with HTTP 400.
        posts: list[dict[str, Any]] = []
        for page_number in range(1, max_pages + 1):
            data = self._post(
                "JobPost/GetListOfJobPosts",
                {"statusId": status_id, "keyword": "", "pageNumber": page_number, "pageSize": page_size},
            )
            summaries = data.get("listOfJobPostSummaries") if isinstance(data, dict) else None
            if not isinstance(summaries, list) or not summaries:
                break
            posts.extend(summaries)
            if len(summaries) < page_size:
                break
        return posts

    def list_active_job_post_ids(self) -> list[int]:
        """Every open job post for whichever account is logged in.

        Replaces a single hard-coded job post: HR can open or close postings
        without anyone updating collector config.
        """
        ids: list[int] = []
        for post in self.list_job_posts():
            status = (post or {}).get("status") or {}
            if str(status.get("titleEn") or "").strip().lower() != "active":
                continue
            try:
                ids.append(int(post["id"]))
            except (KeyError, TypeError, ValueError):
                continue
        return ids

    def get_filtered_application_ids(
        self, job_post_id: int, status: int = 10, sort_by: int = 0
    ) -> list[int]:
        data = self._post(
            "JobPostApplication/GetFilteredApplicationsIds",
            {"status": status, "sortBy": sort_by, "jobPostId": job_post_id},
        )
        if not isinstance(data, list):
            raise JobVisionClientError("Unexpected application-ID response from JobVision")
        ids: list[int] = []
        for value in data:
            try:
                ids.append(int(value))
            except (TypeError, ValueError):
                continue
        return ids

    def get_suggested_cv_cards(self, job_post_id: int, cv_ids: list[int]) -> list[dict[str, Any]]:
        """Hydrate a batch of JobVision "Suggested Resumes" card summaries.

        Confirmed via the employer web app's own network traffic. Unlike the
        other endpoints here, this one returns a JSON *list* under "data", not
        a dict, so `_get`'s dict-unwrapping is bypassed and the envelope is
        read directly.
        """
        payload = self._get(
            "SuggestedCv/GetListOfSuggestedCvCards",
            {"jobpostId": job_post_id, "listOfCvIds": ",".join(str(x) for x in cv_ids)},
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise JobVisionClientError("Unexpected suggested-cv-cards response from JobVision")
        return data

    def list_suggested_cv_ids(self, job_post_id: int, sort_by: int = 1) -> list[int]:
        """Every "Suggested Resume" cvId JobVision has for one job post.

        Confirmed via the employer web app's own network traffic: the
        response's own top-level "listOfAllCvIds" is already the flattened
        union across every suggested-cv "pack" for this job post.
        """
        data = self._get(
            "SuggestedCv/GetListOfFilteredSuggestedPacksWithCvIds",
            {"sortBy": sort_by, "jobPostId": job_post_id},
        )
        ids = data.get("listOfAllCvIds") if isinstance(data, dict) else None
        if not isinstance(ids, list):
            raise JobVisionClientError("Unexpected suggested-cv-id-list response from JobVision")
        return [int(x) for x in ids if isinstance(x, (int, str)) and str(x).strip()]

    def get_suggested_cv_details(self, job_post_id: int, cv_id: int, cvlang: str = "1") -> dict[str, Any]:
        """Full CV detail for one suggested resume: same `cvDetail` shape as
        get_application_details, so it is a drop-in for the existing HR
        filter (jobvision_filter.extract_candidate_facts) and the existing
        Zobin comment builder (company_workflow.complete_comment).
        """
        return self._get(
            "SuggestedCv/GetCvDetails",
            {"jobPostId": job_post_id, "cvId": cv_id, "cvLang": cvlang},
        )


class JobRequirementCache:
    """Small process-local cache; API data is never persisted with credentials."""

    def __init__(self, client: JobVisionClient, ttl_seconds: int = 900):
        self.client = client
        self.ttl_seconds = ttl_seconds
        self._values: dict[int, tuple[float, dict[str, Any], dict[str, Any]]] = {}

    def for_job(self, job_post_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
        cached = self._values.get(job_post_id)
        if cached and time.monotonic() - cached[0] < self.ttl_seconds:
            return cached[1], cached[2]
        header = self.client.get_job_header_data(job_post_id)
        config = self.client.get_matching_config(job_post_id)
        self._values[job_post_id] = (time.monotonic(), header, config)
        return header, config


def compact_filter_report(result: Any) -> str:
    """Serialize only filter evidence; excludes raw CV and personal identifiers."""
    payload = {
        "status": result.status,
        "matched_requirements": result.matched_requirements,
        "unmatched_requirements": result.unmatched_requirements,
        "unclear_requirements": result.unclear_requirements,
        "evidence": result.evidence,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
