from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

from docx import Document
from pypdf import PdfReader


def safe_component(value: str, fallback: str = "unknown") -> str:
    value = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "-", value).strip(" .-")
    value = re.sub(r"\s+", " ", value)
    return value[:120] or fallback


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    if suffix == ".docx":
        return "\n".join(p.text for p in Document(path).paragraphs)
    if suffix in {".txt", ".rtf"}:
        return path.read_text(encoding="utf-8", errors="ignore")
    return ""


def route_file(source: Path, root: Path, profession: str, candidate: str, digest: str) -> Path:
    target_dir = root / safe_component(profession, "نیازمند-بررسی")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{safe_component(candidate, 'resume')}-{digest[:10]}{source.suffix.lower()}"
    shutil.move(str(source), target)
    return target
