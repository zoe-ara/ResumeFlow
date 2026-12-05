from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import requests


@dataclass(frozen=True)
class Requirement:
    key: str
    title: str
    expected: str
    weight: int = 0  # Traceability only; never used as a hiring score.


@dataclass
class CandidateFacts:
    education: list[str]
    software: list[str]
    languages: list[str]
    residence_city: str
    residence_province: str
    military_status: str
    work_experiences: list[str]
    supplemental_text: str = ""


@dataclass
class FilterResult:
    status: str
    matched_requirements: list[dict[str, Any]]
    unmatched_requirements: list[dict[str, Any]]
    unclear_requirements: list[dict[str, Any]]
    evidence: list[str]
    raw_response: str = ""


@dataclass
class _Check:
    requirement: Requirement
    outcome: str
    evidence: str
    source: str = "structured"


def _safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _normalize(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.translate(str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ة": "ه"}))
    text = re.sub(r"[\u200c\u200d\u200e\u200f]", " ", text)
    text = re.sub(r"[^0-9a-zA-Zآ-ی]+", " ", text.casefold())
    return re.sub(r"\s+", " ", text).strip()


def _redact_supplemental_text(value: Any) -> str:
    """Remove common direct identifiers before optional semantic analysis."""
    text = str(value or "")
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[email]", text)
    text = re.sub(r"(?:\+?98|0)?9\d{9}", "[phone]", text)
    text = re.sub(r"https?://\S+", "[url]", text)
    return re.sub(r"\s+", " ", text).strip()[:1200]


def _parse_json(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*?\}", text, re.S)
    if not match:
        raise ValueError("AI response did not contain a JSON object")
    value = json.loads(match.group(0))
    if not isinstance(value, dict):
        raise ValueError("AI response JSON must be an object")
    return value


def build_requirements(matching_config: dict[str, Any]) -> list[Requirement]:
    mapping = [
        ("salary", "حقوق مورد انتظار", "scoreOfSalary"),
        ("military", "وضعیت سربازی", "scoreOfMilitary"),
        ("software", "مهارت نرم افزاری", "scoreOfSoftware"),
        ("language", "مهارت زبان", "scoreOfLanguage"),
        ("locality", "محل سکونت", "scoreOfLocality"),
        ("education", "مدرک تحصیلی", "scoreOfUniversityDegree"),
        ("work_experience_job_category", "سابقه کاری در دسته شغلی", "scoreOfWorkExperienceInJobCategory"),
        ("work_experience_industry", "سابقه کاری در صنعت", "scoreOfWorkExperienceInIndustry"),
        ("seniority", "سطح ارشدیت", "scoreOfSeniorityLevel"),
    ]
    requirements: list[Requirement] = []
    for key, title, config_key in mapping:
        item = matching_config.get(config_key) or {}
        expected = str(item.get("expectedValue") or "").strip()
        if expected:
            requirements.append(Requirement(key, title, expected, _safe_int(item.get("weight"))))
    return requirements


def _title(item: Any, key: str) -> str:
    value = (item or {}).get(key) or {}
    return str(value.get("title") or "").strip() if isinstance(value, dict) else str(value).strip()


def extract_candidate_facts(cv_detail: dict[str, Any]) -> CandidateFacts:
    basic = cv_detail.get("basicInfo") or {}
    education: list[str] = []
    for item in cv_detail.get("listOfEducations") or []:
        parts = [
            _title(item, "educationLevel"),
            _title(item, "educationField"),
            _title(item, "educationFieldType"),
            str(item.get("universityName") or "").strip(),
        ]
        if any(parts):
            education.append(" | ".join(x for x in parts if x))

    software: list[str] = []
    for item in cv_detail.get("listOfSoftwareSkills") or []:
        name, level = _title(item, "software"), _title(item, "skillLevel")
        if name:
            software.append(f"{name}: {level}" if level else name)

    languages: list[str] = []
    for item in cv_detail.get("listOfLanguageSkills") or []:
        name, level = _title(item, "language"), _title(item, "skillLevel")
        if name:
            languages.append(f"{name}: {level}" if level else name)

    work_experiences: list[str] = []
    for item in cv_detail.get("listOfWorkExperiences") or []:
        parts = [str(item.get("jobTitle") or item.get("title") or "").strip(), str(item.get("companyName") or "").strip()]
        if any(parts):
            work_experiences.append(" | ".join(x for x in parts if x))

    about = cv_detail.get("aboutMe") or basic.get("aboutMe") or ""
    return CandidateFacts(
        education=education,
        software=software,
        languages=languages,
        residence_city=_title(basic, "residenceCity"),
        residence_province=_title(basic, "residenceProvince"),
        military_status=_title(basic, "militaryServiceStatus"),
        work_experiences=work_experiences,
        supplemental_text=_redact_supplemental_text(about),
    )


_LEVELS = {
    "basic": 1, "beginner": 1, "مقدماتی": 1, "پایه": 1,
    "intermediate": 2, "متوسط": 2,
    "advanced": 3, "پیشرفته": 3, "حرفه ای": 3,
}


def _level(value: str) -> int | None:
    normalized = _normalize(value)
    for label, rank in _LEVELS.items():
        if _normalize(label) in normalized:
            return rank
    match = re.search(r"(?<!\d)(\d{1,3})(?!\d)", normalized)
    if match:
        percent = int(match.group(1))
        return 1 if percent < 40 else 2 if percent < 75 else 3
    return None


def _entry_name(value: str) -> str:
    return _normalize(value.split(":", 1)[0])


def _check_locality(req: Requirement, facts: CandidateFacts) -> _Check:
    actual = " ".join(x for x in [facts.residence_city, facts.residence_province] if x)
    if not actual:
        return _Check(req, "unclear", "محل سکونت ساختاریافته ثبت نشده است.")
    expected, normalized_actual = _normalize(req.expected), _normalize(actual)
    if expected in normalized_actual or normalized_actual in expected:
        return _Check(req, "matched", f"محل سکونت ساختاریافته: {actual}")
    return _Check(req, "unmatched", f"محل سکونت ساختاریافته متفاوت است: {actual}")


def _check_military(req: Requirement, facts: CandidateFacts) -> _Check:
    actual = _normalize(facts.military_status)
    if not actual:
        return _Check(req, "unclear", "وضعیت سربازی ساختاریافته ثبت نشده است.")
    completed = ("انجام شده", "اتمام خدمت", "پایان خدمت", "کارت پایان خدمت")
    exempt = ("معاف", "معافیت")
    expected = _normalize(req.expected)
    actual_completed = any(_normalize(x) in actual for x in completed)
    expected_completed = any(_normalize(x) in expected for x in completed)
    if expected_completed and actual_completed:
        return _Check(req, "matched", f"وضعیت سربازی ساختاریافته: {facts.military_status}")
    if any(_normalize(x) in expected for x in exempt) and any(_normalize(x) in actual for x in exempt):
        return _Check(req, "matched", f"وضعیت سربازی ساختاریافته: {facts.military_status}")
    return _Check(req, "unmatched", f"وضعیت سربازی ساختاریافته با الزام یکسان نیست: {facts.military_status}")


def _requested_skills(expected: str) -> list[tuple[str, int | None]]:
    requested: list[tuple[str, int | None]] = []
    for part in re.split(r"\s*/\s*|\s*،\s*|\s*,\s*", expected):
        if not part.strip():
            continue
        name = _entry_name(part)
        if name:
            requested.append((name, _level(part)))
    return requested


def _check_skills(req: Requirement, actual_entries: list[str], kind: str) -> _Check:
    if not actual_entries:
        return _Check(req, "unclear", f"داده ساختاریافته {kind} ثبت نشده است.")
    actual = [(_entry_name(x), _level(x), x) for x in actual_entries]
    missing: list[str] = []
    below: list[str] = []
    matched: list[str] = []
    for wanted_name, wanted_level in _requested_skills(req.expected):
        candidates = [x for x in actual if wanted_name in x[0] or x[0] in wanted_name]
        if not candidates:
            missing.append(wanted_name)
            continue
        best = max((x[1] or 0) for x in candidates)
        if wanted_level is not None and best and best < wanted_level:
            below.append(candidates[0][2])
        else:
            matched.append(candidates[0][2])
    if below:
        return _Check(req, "unmatched", f"سطح ساختاریافته کمتر از الزام است: {', '.join(below)}")
    if missing:
        return _Check(req, "unclear", f"در داده ساختاریافته یافت نشد: {', '.join(missing)}")
    return _Check(req, "matched", f"شواهد ساختاریافته: {', '.join(matched)}")


def _check_education(req: Requirement, facts: CandidateFacts) -> _Check:
    if not facts.education:
        return _Check(req, "unclear", "تحصیلات ساختاریافته ثبت نشده است.")
    actual = [_normalize(x) for x in facts.education]
    alternatives = [_normalize(x) for x in re.split(r"\s*,\s*|\s*،\s*", req.expected) if _normalize(x)]
    for item in actual:
        for alternative in alternatives:
            significant = [x for x in alternative.split() if len(x) > 2 and x not in {"کارشناسی", "مهندسی"}]
            if alternative in item or (significant and all(token in item for token in significant)):
                return _Check(req, "matched", "رشته یا گروه تحصیلی ساختاریافته با یکی از گزینه های مجاز منطبق است.")
    return _Check(req, "unmatched", "تحصیلات ساختاریافته با گزینه های اعلام شده منطبق نیست.")


def _deterministic_check(req: Requirement, facts: CandidateFacts) -> _Check:
    if req.key == "locality":
        return _check_locality(req, facts)
    if req.key == "military":
        return _check_military(req, facts)
    if req.key == "software":
        return _check_skills(req, facts.software, "مهارت نرم افزاری")
    if req.key == "language":
        return _check_skills(req, facts.languages, "مهارت زبان")
    if req.key == "education":
        return _check_education(req, facts)
    return _Check(req, "unclear", "برای این الزام تطبیق قطعی ساختاریافته تعریف نشده است.")


def build_prompt(job_title: str, requirements: list[Requirement], facts: CandidateFacts) -> str:
    req_data = [{"key": x.key, "expected": x.expected} for x in requirements]
    # Only fields useful for unresolved requirements are sent. Direct identifiers are absent.
    candidate = {
        "education": facts.education,
        "software": facts.software,
        "languages": facts.languages,
        "city": facts.residence_city,
        "military": facts.military_status,
        "work": facts.work_experiences[:8],
        "supplemental_text": facts.supplemental_text,
    }
    return (
        "نقش: استخراج شواهد برای بررسی انسانی HR، نه تصمیم استخدام. "
        "فقط requirementهای داده شده را بررسی کن؛ حدس نزن. "
        "نبودن داده را unclear بدان. فقط JSON بده.\n"
        f"job={job_title[:120]}\n"
        f"requirements={json.dumps(req_data, ensure_ascii=False, separators=(',', ':'))}\n"
        f"candidate={json.dumps(candidate, ensure_ascii=False, separators=(',', ':'))}\n"
        '{"matched":[],"unmatched":[],"unclear":[]}'
    )


def _ai_checks(
    job_title: str,
    requirements: list[Requirement],
    facts: CandidateFacts,
    base_url: str,
    model: str,
) -> tuple[list[_Check], str]:
    if not requirements:
        return [], ""
    response = requests.post(
        base_url.rstrip("/") + "/api/generate",
        json={
            "model": model,
            "prompt": build_prompt(job_title, requirements, facts),
            "stream": False,
            "format": "json",
            "options": {"temperature": 0, "num_predict": 100, "num_ctx": 4096},
        },
        timeout=180,
    )
    response.raise_for_status()
    raw = str(response.json().get("response") or "")
    data = _parse_json(raw)
    groups: dict[str, set[str]] = {}
    for outcome in ("matched", "unmatched", "unclear"):
        value = data.get(outcome, [])
        groups[outcome] = {str(x).strip() for x in value} if isinstance(value, list) else set()
    checks: list[_Check] = []
    for req in requirements:
        memberships = [outcome for outcome, keys in groups.items() if req.key in keys]
        outcome = memberships[0] if len(memberships) == 1 else "unclear"
        checks.append(_Check(req, outcome, f"بررسی معنایی Qwen: {outcome}", source="ai"))
    return checks, raw


def _report(check: _Check) -> dict[str, Any]:
    return {
        "key": check.requirement.key,
        "requirement": check.requirement.title,
        "expected": check.requirement.expected,
        "outcome": check.outcome,
        "evidence": check.evidence,
        "source": check.source,
    }


def filter_resume_with_ollama(
    job_title: str,
    requirements: list[Requirement],
    facts: CandidateFacts,
    base_url: str,
    model: str,
) -> FilterResult:
    if not requirements:
        # No requirements configured for this job post: forward every readable
        # resume for human HR review instead of silently dropping it.
        return FilterResult(
            "MATCH_FOR_HR_REVIEW", [], [], [],
            ["هیچ الزامی برای این آگهی تعریف نشده؛ رزومه بدون فیلتر هوش مصنوعی برای بررسی منابع انسانی ارسال شد."],
        )

    deterministic = [_deterministic_check(req, facts) for req in requirements]
    resolved = [x for x in deterministic if x.outcome != "unclear"]
    unresolved = [x.requirement for x in deterministic if x.outcome == "unclear"]
    raw = ""
    if unresolved:
        try:
            semantic, raw = _ai_checks(job_title, unresolved, facts, base_url, model)
        except Exception as exc:
            semantic = [
                _Check(req, "unclear", f"AI unavailable; human review required ({type(exc).__name__}).", source="ai_error")
                for req in unresolved
            ]
        checks = resolved + semantic
    else:
        checks = resolved

    matched = [_report(x) for x in checks if x.outcome == "matched"]
    unmatched = [_report(x) for x in checks if x.outcome == "unmatched"]
    unclear = [_report(x) for x in checks if x.outcome == "unclear"]
    # Status is derived in Python. Qwen is never allowed to choose it.
    status = "NO_MATCH" if unmatched else "UNCLEAR" if unclear else "MATCH_FOR_HR_REVIEW"
    evidence = [f"{x.requirement.key}: {x.evidence}" for x in checks]
    return FilterResult(status, matched, unmatched, unclear, evidence, raw)
