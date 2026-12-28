"""Дрібні помічники для імен файлів, типів вмісту й шляхів."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlparse

AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus",
    ".aiff", ".aif", ".wma", ".webm", ".mp4",
}

CONTENT_TYPE_EXT = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/vnd.wave": ".wav",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/aacp": ".aac",
    "audio/ogg": ".ogg",
    "application/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/aiff": ".aiff",
    "audio/x-aiff": ".aiff",
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/x-ms-wma": ".wma",
    "audio/wma": ".wma",
}

_GENERIC_TYPES = {"", "application/octet-stream", "binary/octet-stream"}

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
}


def ext_from_content_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return CONTENT_TYPE_EXT.get(content_type.split(";")[0].strip().lower(), "")


def is_audio_content_type(content_type: str | None) -> bool:
    ct = (content_type or "").split(";")[0].strip().lower()
    return ct.startswith("audio/") or ct in {"application/ogg"}


def is_generic_content_type(content_type: str | None) -> bool:
    ct = (content_type or "").split(";")[0].strip().lower()
    return ct in _GENERIC_TYPES


def has_audio_extension(url_or_path: str | None) -> bool:
    if not url_or_path:
        return False
    path = urlparse(url_or_path).path if "://" in url_or_path else url_or_path
    return Path(unquote(path)).suffix.lower() in AUDIO_EXTENSIONS


def clean_name(name: str, *, fallback: str = "track", max_len: int = 120) -> str:
    """Безпечне ім'я файлу без розширення (Windows-правила)."""
    name = _INVALID_CHARS.sub(" ", name or "")
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        return fallback
    if name.split(".")[0].upper() in _RESERVED_NAMES:
        name = "_" + name
    name = name[:max_len].rstrip(" .")
    return name or fallback


def humanize(stem: str) -> str:
    """«Daft_Punk_-_One_More_Time» → «Daft Punk - One More Time» для показу."""
    text = re.sub(r"[_]+", " ", stem or "")
    text = re.sub(r"\s+", " ", text).strip(" -–—")
    return text or stem


def filename_from_url(url: str) -> str:
    """Назва файлу з останнього сегмента шляху URL (без декодування у шлях)."""
    try:
        path = urlparse(url).path
    except ValueError:
        return ""
    return unquote(path.rstrip("/").rsplit("/", 1)[-1]) if path else ""


def filename_from_disposition(value: str | None) -> str | None:
    """Витягує ім'я файлу із заголовка Content-Disposition."""
    if not value:
        return None
    m = re.search(r"filename\*\s*=\s*([^']*)'[^']*'([^;]+)", value, re.I)
    if m:
        charset = m.group(1).strip() or "utf-8"
        raw = m.group(2).strip().strip('"')
        try:
            return unquote(raw, encoding=charset, errors="replace")
        except LookupError:
            return unquote(raw)
    m = re.search(r'filename\s*=\s*"([^"]+)"', value, re.I) or re.search(
        r"filename\s*=\s*([^;]+)", value, re.I
    )
    if m:
        return m.group(1).strip()
    return None


def unique_path(folder: Path, stem: str, suffix: str = ".mp3") -> Path:
    """Шлях, що ще не існує: «Назва.mp3», «Назва (2).mp3», …"""
    candidate = folder / f"{stem}{suffix}"
    counter = 2
    while candidate.exists():
        candidate = folder / f"{stem} ({counter}){suffix}"
        counter += 1
    return candidate


def looks_like_mp3(path: Path) -> bool:
    """Груба перевірка за сигнатурою: ID3 або синхрокадр MPEG."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(3)
    except OSError:
        return False
    if len(head) < 2:
        return False
    if head[:3] == b"ID3":
        return True
    return head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
