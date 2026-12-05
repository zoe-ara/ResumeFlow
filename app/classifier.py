from __future__ import annotations

import json
import re
from dataclasses import dataclass

import requests

from .settings import Settings


@dataclass
class Classification:
    label: str
    reason: str


KEYWORDS = {
    "نرم‌افزار": ["python", "java", "javascript", "react", "backend", "frontend", "برنامه نویس", "برنامه‌نویس"],
    "داده و هوش مصنوعی": ["machine learning", "data scientist", "هوش مصنوعی", "یادگیری ماشین", "sql", "pandas"],
    "شبکه و زیرساخت": ["devops", "linux", "docker", "kubernetes", "network", "شبکه"],
    "مالی و حسابداری": ["حسابدار", "حسابداری", "مالی", "خزانه", "audit"],
    "فروش": ["فروش", "sales", "بازرگانی"],
    "بازاریابی": ["marketing", "بازاریابی", "seo", "محتوا"],
    "منابع انسانی": ["منابع انسانی", "human resources", "recruitment", "استخدام"],
    "طراحی": ["graphic", "گرافیک", "ui", "ux", "طراح"],
    "مدیریت محصول": ["product manager", "مدیر محصول", "product owner"],
    "مهندسی صنایع": ["مهندسی صنایع", "کنترل پروژه", "برنامه ریزی تولید"],
    "مهندسی مکانیک": ["مهندسی مکانیک", "solidworks", "catia"],
    "مهندسی برق": ["مهندسی برق", "الکترونیک", "plc"],
    "پشتیبانی و خدمات مشتری": ["پشتیبانی", "خدمات مشتری", "call center"],
    "حقوقی": ["حقوق", "وکیل", "قرارداد"],
}


def _parse_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("AI response did not contain JSON")
    return json.loads(match.group(0))


def classify_rules(text: str, labels: list[str]) -> Classification:
    lowered = text.casefold()
    scores = {label: sum(lowered.count(word.casefold()) for word in words) for label, words in KEYWORDS.items() if label in labels}
    if not scores or max(scores.values()) == 0:
        return Classification("سایر" if "سایر" in labels else labels[0], "کلیدواژه کافی پیدا نشد")
    label = max(scores, key=scores.get)
    return Classification(label, f"امتیاز کلیدواژه: {scores[label]}")


def classify(text: str, settings: Settings) -> Classification:
    if settings.ai_provider == "rules":
        return classify_rules(text, settings.labels)

    prompt = (
        "رزومه زیر را فقط در یکی از برچسب‌های مجاز دسته‌بندی کن. "
        "فقط JSON با کلیدهای label و reason برگردان. برچسب‌ها: "
        + json.dumps(settings.labels, ensure_ascii=False)
        + "\nرزومه:\n"
        + text[:14000]
    )
    if settings.ai_provider == "ollama":
        response = requests.post(
            settings.ai_base_url.rstrip("/") + "/api/generate",
            json={"model": settings.ai_model, "prompt": prompt, "stream": False, "format": "json"},
            timeout=120,
        )
        response.raise_for_status()
        data = _parse_json(response.json()["response"])
    elif settings.ai_provider == "openai-compatible":
        response = requests.post(
            settings.ai_base_url.rstrip("/") + "/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.ai_api_key}", "Content-Type": "application/json"},
            json={"model": settings.ai_model, "messages": [{"role": "user", "content": prompt}], "temperature": 0},
            timeout=120,
        )
        response.raise_for_status()
        data = _parse_json(response.json()["choices"][0]["message"]["content"])
    else:
        raise ValueError(f"Unknown AI_PROVIDER: {settings.ai_provider}")

    label = str(data.get("label", ""))
    if label not in settings.labels:
        raise ValueError("AI returned a label outside the allow-list")
    return Classification(label, str(data.get("reason", ""))[:1000])
