"""Конвеєр «посилання → MP3»: один активний процес із прогресом і скасуванням."""

from __future__ import annotations

import copy
import os
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .config import Settings, display_folder
from .convert import encode_to_mp3
from .download import MAX_BYTES, stream_to_file
from .errors import Cancelled, Notice, UserError
from .media import (
    AUDIO_EXTENSIONS,
    clean_name,
    ext_from_content_type,
    filename_from_disposition,
    filename_from_url,
    has_audio_extension,
    humanize,
    is_audio_content_type,
    is_generic_content_type,
    looks_like_mp3,
    unique_path,
)
from .providers import (
    INVALID_MESSAGE,
    Link,
    classify,
    looks_like_soundcloud_track,
    normalize_local_path,
    normalize_url,
    service_notice,
    soundcloud_page_notice,
)
from .soundcloud import SoundCloud, SoundCloudAuthRequired, SoundCloudUnavailable

SERVICE_KINDS = ("spotify", "youtube", "youtube_music")
VIDEO_CONTAINER_TYPES = ("video/mp4", "video/webm", "video/ogg")

EncodeFn = Callable[..., None]


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        soundcloud: SoundCloud | None = None,
        *,
        encode: EncodeFn | None = None,
    ) -> None:
        self.settings = settings
        self.soundcloud = soundcloud if soundcloud is not None else SoundCloud(settings)
        self._encode = encode or encode_to_mp3
        self._lock = threading.RLock()
        self._state: dict = {"state": "idle"}
        self._thread: threading.Thread | None = None
        self._cancel: threading.Event | None = None

    # ------------------------------------------------------------ публічне API

    def status(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._state)

    def start(self, raw_url: str) -> dict:
        """Приймає посилання або шлях до локального файлу.

        Повертає {'accepted': True} або причину відмови.
        """
        text = (raw_url or "").strip()
        url = normalize_url(text)
        if url:
            link = classify(url)
        else:
            local = normalize_local_path(text)
            if not local:
                return {"accepted": False, "kind": "invalid", "message": INVALID_MESSAGE}
            link = Link("local", local, "")

        if link.kind in SERVICE_KINDS:
            notice = service_notice(link.kind)
            return {
                "accepted": False, "kind": "notice",
                "title": notice.title, "message": notice.message,
            }
        if link.kind == "soundcloud":
            precheck = self._soundcloud_precheck(link.url)
            if precheck is not None:
                return precheck
        if link.kind == "local":
            problem = self._local_precheck(link.url)
            if problem is not None:
                return problem

        with self._lock:
            if self._state.get("state") == "working":
                return {"accepted": False, "kind": "busy"}
            cancel = threading.Event()
            self._cancel = cancel
            self._state = {"state": "working", "title": None, "phase": "resolving", "percent": None}
            thread = threading.Thread(
                target=self._run, args=(link, cancel), daemon=True, name="sound2mp3-job"
            )
            self._thread = thread
            thread.start()
        return {"accepted": True}

    def cancel(self) -> bool:
        with self._lock:
            if self._state.get("state") != "working" or self._cancel is None:
                return False
            if self._cancel.is_set():
                return False
            self._cancel.set()
            return True

    def reset(self) -> bool:
        """Повертає стан у «очікування» (коли користувач закрив результат)."""
        with self._lock:
            if self._state.get("state") == "working":
                return False
            self._state = {"state": "idle"}
            return True

    def wait(self, timeout: float = 30.0) -> dict:
        """Чекає завершення поточної задачі (для тестів і скриптів)."""
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                thread = self._thread
                state = self._state.get("state")
                snapshot = copy.deepcopy(self._state)
            if state != "working" and (thread is None or not thread.is_alive()):
                return snapshot
            if time.monotonic() >= deadline:
                return snapshot
            time.sleep(0.02)

    # ------------------------------------------------------------ внутрішнє

    @staticmethod
    def _track_label(info: dict) -> str:
        title = str(info.get("title") or "").strip()
        artist = str(info.get("artist") or "").strip()
        if title and artist:
            return f"«{title}» — {artist}"
        return f"«{title or artist}»"

    @staticmethod
    def _soundcloud_offline_message(info: dict | None) -> str:
        """Пояснення, коли SoundCloud не підключено (без ключів), але трек упізнано."""
        if not info:
            return (
                "Додайте ключі застосунку у файл .env (інструкція в README) — "
                "або вставте пряме посилання на аудіофайл чи шлях до файлу на диску."
            )
        label = Pipeline._track_label(info)
        allowed = info.get("download_allowed")
        if allowed is True:
            return (
                f"Це трек {label}. Автор дозволив завантаження: відкрийте трек на soundcloud.com "
                "(безкоштовний акаунт), натисніть «Download file» і вставте шлях до завантаженого "
                "файлу сюди. Автоматичне завантаження потребує ключів SoundCloud у .env (див. README)."
            )
        if allowed is None:
            return (
                f"Це трек {label}. Додайте ключі застосунку у файл .env (інструкція в README) — "
                "або відкрийте трек на soundcloud.com: якщо автор увімкнув завантаження, там буде "
                "кнопка «Download file»; завантажений файл вставте сюди шляхом."
            )
        return (
            f"Це трек {label}. Додайте ключі застосунку у файл .env (інструкція в README) — "
            "або вставте пряме посилання на аудіофайл чи шлях до файлу на диску."
        )

    def _soundcloud_precheck(self, url: str) -> dict | None:
        sc = self.soundcloud
        # Короткі посилання on.soundcloud.com/<код> ведуть на звичайну сторінку SoundCloud.
        target = sc.expand_short_link(url) or url

        # Чи це взагалі окремий трек (не залежить від ключів і входу).
        page_problem = soundcloud_page_notice(target)
        if page_problem is not None:
            return {
                "accepted": False, "kind": "notice",
                "title": page_problem.title, "message": page_problem.message,
            }

        state = sc.status()["state"]
        if state == "connected":
            return None

        # Без ключів чи входу все одно можна сказати про трек більше: назву, виконавця
        # й чи автор узагалі дозволив завантаження (публічні дані, без API-ключів).
        info = None
        if state in ("not_configured", "disconnected") and looks_like_soundcloud_track(target):
            info = sc.public_track_info(target)

        if info and info.get("download_allowed") is False:
            return {
                "accepted": False, "kind": "notice",
                "title": "Завантаження вимкнено",
                "message": (
                    f"Це трек {self._track_label(info)}. Автор вимкнув завантаження для нього, "
                    "тож офіційно завантажити трек не можна — ні із сайту SoundCloud, ні через API."
                ),
            }
        if state == "not_configured":
            return {
                "accepted": False, "kind": "notice",
                "title": "SoundCloud не підключено",
                "message": self._soundcloud_offline_message(info),
            }
        if state == "pending":
            return {
                "accepted": False, "kind": "notice",
                "title": "Вхід ще не завершено",
                "message": "Завершіть вхід у SoundCloud у браузері, а потім вставте посилання ще раз.",
            }
        if state == "disconnected":
            return {
                "accepted": False, "kind": "notice",
                "title": "Потрібно увійти в SoundCloud",
                "message": (
                    "Натисніть «Увійти» біля напису SoundCloud унизу вікна, щоб увімкнути "
                    "посилання SoundCloud. Прямі посилання на аудіофайли працюють і без входу."
                ),
            }
        return None

    @staticmethod
    def _local_precheck(path_str: str) -> dict | None:
        """Швидка перевірка локального файлу до запуску завдання (помилка — під полем)."""
        path = Path(path_str)

        def bad(message: str) -> dict:
            return {"accepted": False, "kind": "invalid", "message": message}

        try:
            if not path.exists():
                return bad("Файл не знайдено. Перевірте шлях до нього.")
            if path.is_dir():
                return bad("Це тека, а не аудіофайл. Вкажіть шлях до файлу.")
            if path.suffix.lower() not in AUDIO_EXTENSIONS:
                return bad(
                    "Це не аудіофайл. Підтримуються mp3, wav, flac, m4a, aac, ogg, opus, aiff, wma, webm, mp4."
                )
            size = path.stat().st_size
        except OSError:
            return bad("Не вдалося відкрити файл. Перевірте шлях і права доступу.")
        if size <= 0:
            return bad("Файл порожній.")
        if size > MAX_BYTES:
            return bad("Файл завеликий: понад 500 МБ.")
        return None

    def _update(self, **changes) -> None:
        with self._lock:
            if self._state.get("state") == "working":
                self._state.update(changes)

    def _run(self, link: Link, cancel: threading.Event) -> None:
        temp_dir = Path(tempfile.mkdtemp(prefix="sound2mp3-"))
        try:
            try:
                result = self._produce(link, cancel, temp_dir)
                final: dict = {"state": "done", **result}
            except Cancelled:
                final = {"state": "idle", "cancelled": True}
            except Notice as exc:
                final = {"state": "notice", "title": exc.title, "message": exc.message}
            except SoundCloudAuthRequired:
                final = {
                    "state": "notice",
                    "title": "Потрібно увійти в SoundCloud",
                    "message": (
                        "Вхід у SoundCloud прострочено або скасовано. "
                        "Натисніть «Увійти» внизу вікна й спробуйте ще раз."
                    ),
                }
            except SoundCloudUnavailable as exc:
                final = {
                    "state": "error",
                    "title": "Не вдалося отримати трек",
                    "message": "SoundCloud зараз недоступний. Перевірте інтернет і спробуйте ще раз.",
                    "details": str(exc),
                    "retry": True,
                }
            except UserError as exc:
                final = {
                    "state": "error",
                    "title": exc.title,
                    "message": exc.message,
                    "details": exc.details,
                    "retry": True,
                }
            except Exception as exc:  # noqa: BLE001 — остання лінія захисту
                final = {
                    "state": "error",
                    "title": "Не вдалося",
                    "message": "Щось пішло не так. Спробуйте ще раз.",
                    "details": f"{type(exc).__name__}: {exc}",
                    "retry": True,
                }
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

        with self._lock:
            self._state = final
            self._thread = None

    @staticmethod
    def _accept_audio(content_type: str, headers, url: str) -> None:
        if is_audio_content_type(content_type) or content_type in VIDEO_CONTAINER_TYPES:
            return
        if is_generic_content_type(content_type):
            disposition = headers.get("Content-Disposition") if headers is not None else None
            if has_audio_extension(url) or has_audio_extension(filename_from_disposition(disposition) or ""):
                return
        raise Notice(
            "Це не аудіофайл",
            "За посиланням немає аудіофайлу. Перевірте, що воно веде прямо на файл.",
        )

    def _produce(self, link: Link, cancel: threading.Event, temp_dir: Path) -> dict:
        download_path = temp_dir / "download.bin"
        headers: dict[str, str] = {}
        metadata: dict[str, str] = {}
        raw_name = ""
        display_title: str | None = None
        source: Path | None = None

        def on_progress(done: int, total: int | None) -> None:
            percent = round(done * 100 / total, 1) if total else None
            self._update(percent=percent)

        def accept(content_type: str, response_headers, final_url: str) -> None:
            self._accept_audio(content_type, response_headers, final_url or link.url)

        if link.kind == "soundcloud":
            self._update(phase="resolving", title=None, percent=None)
            track = self.soundcloud.resolve(link.url)
            if not track.get("downloadable") or not track.get("download_url"):
                raise Notice(
                    "Завантаження вимкнено",
                    "Автор вимкнув завантаження для цього треку. Спробуйте інше посилання.",
                )
            display_title = track["display_title"]
            raw_name = display_title
            metadata = {"title": track["title"], "artist": track["artist"]}
            headers = self.soundcloud.auth_headers()
            self._update(phase="downloading", title=display_title, percent=None)
            dl = stream_to_file(
                track["download_url"], download_path,
                cancel=cancel, accept=accept, on_progress=on_progress,
                headers=headers, strip_auth_on_redirect=True,
            )
        elif link.kind == "local":
            # Уже завантажений файл (наприклад, офіційною кнопкою «Download file» на SoundCloud):
            # нічого не завантажуємо, лише конвертуємо в MP3.
            source = Path(link.url)
            raw_name = source.stem
            display_title = humanize(raw_name)
            initial_phase = "saving" if source.suffix.lower() == ".mp3" else "converting"
            self._update(phase=initial_phase, title=display_title, percent=None)
            if not source.is_file():
                raise UserError(
                    "Файл не знайдено або він недоступний. Перевірте шлях.",
                    title="Не вдалося прочитати файл",
                )
        else:
            url_name = filename_from_url(link.url)
            preliminary = clean_name(Path(url_name).stem, fallback="") if url_name else ""
            if preliminary:
                raw_name = preliminary
                display_title = humanize(preliminary)
            self._update(phase="downloading", title=display_title, percent=None)
            dl = stream_to_file(
                link.url, download_path,
                cancel=cancel, accept=accept, on_progress=on_progress,
            )

            # Уточнюємо назву за Content-Disposition або за фінальним URL після редиректів.
            better = filename_from_disposition(dl.filename) or filename_from_url(dl.final_url)
            if better:
                candidate = clean_name(Path(better).stem, fallback="")
                if candidate:
                    raw_name = candidate
            if not raw_name:
                raw_name = "track"
            display_title = humanize(raw_name)
            self._update(title=display_title)

        if cancel.is_set():
            raise Cancelled()

        stem = clean_name(raw_name, fallback="track")
        if source is not None:
            already_mp3 = looks_like_mp3(source)
            media_path = source
        else:
            content_type = dl.content_type
            weak_type = not is_audio_content_type(content_type) and content_type not in VIDEO_CONTAINER_TYPES
            already_mp3 = content_type in ("audio/mpeg", "audio/mp3") or (
                weak_type and looks_like_mp3(download_path)
            )
            media_path = download_path

        out_dir = Path(self.settings.output_dir)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise UserError(
                "Не вдалося створити теку для збереження. Перевірте права доступу або змініть теку.",
                title="Не вдалося зберегти файл",
                details=str(exc),
            ) from None

        final_path = unique_path(out_dir, stem, ".mp3")
        partial = out_dir / f".{final_path.stem}.{uuid.uuid4().hex[:8]}.part.mp3"

        try:
            if already_mp3:
                self._update(phase="saving", percent=None)
                try:
                    shutil.copyfile(media_path, partial)
                except OSError as exc:
                    if source is not None:
                        raise UserError(
                            "Не вдалося прочитати файл. Можливо, він відкритий іншою програмою або зник.",
                            title="Не вдалося прочитати файл",
                            details=str(exc),
                        ) from None
                    raise
                quality = "MP3 · без перекодування"
                reencoded = False
            else:
                self._update(phase="converting", percent=None)
                self._encode(media_path, partial, cancel=cancel, metadata=metadata)
                quality = "MP3 · 320 kbps"
                reencoded = True
            if cancel.is_set():
                raise Cancelled()
            os.replace(partial, final_path)
        except OSError as exc:
            raise UserError(
                "Не вдалося зберегти файл MP3 у вибрану теку. Перевірте місце на диску й права доступу.",
                title="Не вдалося зберегти файл",
                details=str(exc),
            ) from None
        finally:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass

        return {
            "title": display_title or stem,
            "file_name": final_path.name,
            "path": str(final_path),
            "folder": str(out_dir),
            "folder_display": display_folder(out_dir),
            "size_bytes": final_path.stat().st_size,
            "quality": quality,
            "reencoded": reencoded,
        }
