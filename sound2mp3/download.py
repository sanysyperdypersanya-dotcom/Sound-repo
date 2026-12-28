"""Завантаження файлу за посиланням із прогресом, скасуванням і перевіркою типу."""

from __future__ import annotations

import http.client
import socket
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin

from .errors import Cancelled, UserError

USER_AGENT = "Sound2MP3/0.1 (local desktop tool)"
CHUNK_SIZE = 64 * 1024
MAX_BYTES = 500 * 1024 * 1024
READ_TIMEOUT = 30.0
DOWNLOAD_TITLE = "Не вдалося завантажити файл"

AcceptCallback = Callable[[str, object, str], None]
ProgressCallback = Callable[[int, int | None], None]


@dataclass
class DownloadResult:
    content_type: str
    content_length: int | None
    total_bytes: int
    final_url: str
    filename: str | None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Не дає urllib самому йти за редиректом: тоді ми керуємо заголовками."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http_error(code: int, details: str = "") -> UserError:
    if code == 404:
        message = "За посиланням нічого не знайдено (помилка 404). Перевірте посилання."
    elif code in (401, 403):
        message = (
            f"Сервер не віддав файл (помилка {code}). "
            "Можливо, потрібен вхід або файл недоступний."
        )
    elif code == 429:
        message = "Сервер тимчасово обмежив запити. Спробуйте за кілька хвилин."
    elif 500 <= code < 600:
        message = (
            f"Сервер джерела тимчасово недоступний (помилка {code}). Спробуйте ще раз."
        )
    else:
        message = f"Сервер повернув помилку {code}. Спробуйте інше посилання."
    return UserError(message, title=DOWNLOAD_TITLE, details=details)


def _network_error(details: str) -> UserError:
    return UserError(
        "Не вдалося завантажити файл. Перевірте інтернет і спробуйте ще раз.",
        title=DOWNLOAD_TITLE,
        details=details,
    )


def _open(
    url: str,
    headers: dict[str, str],
    *,
    timeout: float,
    strip_auth_on_redirect: bool,
    cancel: threading.Event | None,
    max_redirects: int = 6,
):
    current_url = url
    current_headers = {"User-Agent": USER_AGENT, "Accept": "*/*", **headers}
    for _ in range(max_redirects + 1):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        request = urllib.request.Request(current_url, headers=current_headers)
        try:
            response = _OPENER.open(request, timeout=timeout)
            return response, current_url
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                location = exc.headers.get("Location")
                exc.close()
                if location:
                    current_url = urljoin(current_url, location)
                    if strip_auth_on_redirect:
                        current_headers = {
                            k: v for k, v in current_headers.items()
                            if k.lower() != "authorization"
                        }
                    continue
                raise _http_error(exc.code) from None
            details = f"HTTP {exc.code} {exc.reason}"
            exc.close()
            raise _http_error(exc.code, details) from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise _network_error(f"{type(exc).__name__}: {reason}") from None
    raise UserError(
        "Сервер забагато разів перенаправляє запит. Спробуйте інше посилання.",
        title=DOWNLOAD_TITLE,
    )


def header_content_type(headers) -> str:
    """Тип вмісту без параметрів; порожній рядок, якщо заголовка немає."""
    raw = headers.get("Content-Type") if headers is not None else None
    if raw is None:
        return ""
    return raw.split(";")[0].strip().lower()


def stream_to_file(
    url: str,
    dest: Path,
    *,
    cancel: threading.Event,
    accept: AcceptCallback,
    on_progress: ProgressCallback | None = None,
    headers: dict[str, str] | None = None,
    strip_auth_on_redirect: bool = False,
    max_bytes: int = MAX_BYTES,
    timeout: float = READ_TIMEOUT,
) -> DownloadResult:
    """Завантажує url у dest. accept() може відхилити вміст, кинувши виняток."""
    response, final_url = _open(
        url,
        headers or {},
        timeout=timeout,
        strip_auth_on_redirect=strip_auth_on_redirect,
        cancel=cancel,
    )
    try:
        content_type = header_content_type(response.headers)
        accept(content_type, response.headers, final_url)

        raw_length = response.headers.get("Content-Length")
        total: int | None = None
        if raw_length and raw_length.strip().isdigit():
            total = int(raw_length.strip())
        if total is not None and total > max_bytes:
            raise UserError(
                f"Файл завеликий (понад {max_bytes // (1024 * 1024)} МБ).",
                title=DOWNLOAD_TITLE,
            )

        done = 0
        try:
            with open(dest, "wb") as fh:
                while True:
                    if cancel.is_set():
                        raise Cancelled()
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > max_bytes:
                        raise UserError(
                            f"Файл завеликий (понад {max_bytes // (1024 * 1024)} МБ).",
                            title=DOWNLOAD_TITLE,
                        )
                    fh.write(chunk)
                    if on_progress is not None:
                        on_progress(done, total)
        except (http.client.HTTPException, OSError, socket.timeout) as exc:
            if isinstance(exc, OSError) and cancel.is_set():
                raise Cancelled() from None
            raise UserError(
                "З’єднання обірвалося, файл завантажено не повністю. Спробуйте ще раз.",
                title=DOWNLOAD_TITLE,
                details=f"{type(exc).__name__}: {exc}",
            ) from None

        if done == 0:
            raise UserError(
                "Сервер повернув порожній файл. Спробуйте інше посилання.",
                title=DOWNLOAD_TITLE,
            )
        return DownloadResult(
            content_type=content_type,
            content_length=total,
            total_bytes=done,
            final_url=final_url,
            filename=response.headers.get("Content-Disposition"),
        )
    finally:
        response.close()
