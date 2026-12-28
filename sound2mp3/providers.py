"""Розпізнавання посилань і чесні повідомлення для сервісів без завантаження."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from .errors import Notice

INVALID_MESSAGE = (
    "Це не схоже на посилання чи шлях до файлу. Вставте повну адресу (https://…) "
    "або повний шлях на кшталт C:\\Музика\\трек.flac"
)

SPOTIFY_HOSTS = {
    "open.spotify.com", "play.spotify.com", "spotify.com", "www.spotify.com", "spotify.link",
}
YOUTUBE_MUSIC_HOSTS = {"music.youtube.com"}
YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be",
    "youtube-nocookie.com", "www.youtube-nocookie.com",
}
SOUNDCLOUD_HOSTS = {
    "soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com",
}

_BARE_HOST = re.compile(r"^[\w.-]+\.[a-z]{2,}(?::\d{1,5})?(?:[/?#].*)?$", re.I)

SERVICE_NAMES = {
    "spotify": "Spotify",
    "youtube_music": "YouTube Music",
    "youtube": "YouTube",
}


@dataclass(frozen=True)
class Link:
    kind: str  # soundcloud | spotify | youtube_music | youtube | direct | local
    url: str  # для local — повний шлях до файлу
    host: str


def normalize_url(raw: str) -> str | None:
    """Повертає чистий http(s)-URL або None, якщо це не схоже на посилання."""
    text = (raw or "").strip().strip("<>«»\"'")
    if not text or any(ch.isspace() for ch in text):
        return None
    if "://" not in text:
        if not _BARE_HOST.match(text):
            return None
        text = "https://" + text
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    host = parsed.hostname or ""
    if not host or ("." not in host and host != "localhost"):
        return None
    return parsed._replace(fragment="").geturl()


_WIN_DRIVE = re.compile(r"^[A-Za-z]:\\")


def normalize_local_path(raw: str) -> str | None:
    """Повертає повний шлях до локального файлу або None, якщо це не шлях.

    Приймає шлях Windows (C:\\…, C:/…, \\\\server\\share\\…), шлях у лапках
    (як дає «Копіювати як шлях»), file:///C:/… та абсолютні POSIX-шляхи.
    Відносні назви на кшталт «track.wav» не приймаються: вони неоднозначні з URL.
    """
    text = (raw or "").strip().strip("\"'«»<>").strip()
    if not text or "\n" in text or "\r" in text:
        return None
    if text.lower().startswith("file:"):
        parsed = urlparse(text)
        if parsed.scheme.lower() != "file" or parsed.netloc not in ("", "localhost"):
            return None
        path = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:", path):
            path = path[1:]  # /C:/… → C:/…
        if not path:
            return None
        text = path
    if "://" in text:
        return None
    if os.name == "nt":
        candidate = text.replace("/", "\\")
        if _WIN_DRIVE.match(candidate) or candidate.startswith("\\\\"):
            return candidate
        return None
    if text.startswith("/") or text.startswith("~/"):
        return str(Path(text).expanduser())
    return None


def classify(url: str) -> Link:
    host = (urlparse(url).hostname or "").lower()
    if host in SOUNDCLOUD_HOSTS or host.endswith(".soundcloud.com"):
        return Link("soundcloud", url, host)
    if host in SPOTIFY_HOSTS or host.endswith(".spotify.com"):
        return Link("spotify", url, host)
    if host in YOUTUBE_MUSIC_HOSTS:
        return Link("youtube_music", url, host)
    if host in YOUTUBE_HOSTS or host.endswith(".youtube.com"):
        return Link("youtube", url, host)
    return Link("direct", url, host)


def service_notice(kind: str) -> Notice:
    name = SERVICE_NAMES.get(kind, "Цей сервіс")
    return Notice(
        "Звідси завантажити аудіо не можна",
        f"{name} не дає завантажити аудіо. Вставте пряме посилання на аудіофайл "
        "або трек SoundCloud, де автор увімкнув завантаження.",
    )


# Службові розділи SoundCloud, які ніколи не є треком.
_SOUNDCLOUD_RESERVED_ROOTS = {
    "discover", "search", "stream", "you", "upload", "charts",
    "messages", "notifications", "settings",
}
# Другий сегмент, що означає набір треків: soundcloud.com/<автор>/sets/<назва>.
_SOUNDCLOUD_COLLECTION_SEGMENTS = {"sets", "albums"}

_TRACK_LIKE = "Воно має вигляд soundcloud.com/виконавець/назва."


def looks_like_soundcloud_track(url: str) -> bool:
    """Груба перевірка форми: soundcloud.com/<автор>/<трек> — не набір і не службова сторінка."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host == "on.soundcloud.com" or not (host in SOUNDCLOUD_HOSTS or host.endswith(".soundcloud.com")):
        return False
    segments = [unquote(part) for part in parsed.path.split("/") if part]
    if len(segments) < 2:
        return False
    if segments[0].lower() in _SOUNDCLOUD_RESERVED_ROOTS:
        return False
    return segments[1].lower() not in _SOUNDCLOUD_COLLECTION_SEGMENTS


def soundcloud_page_notice(url: str) -> Notice | None:
    """Пояснює одразу, якщо посилання SoundCloud веде не на окремий трек.

    Перевірка не потребує ключів і входу: працює ще до звернення до API, тож
    людина бачить справжню причину («це сторінка Discover»), а не «не підключено».
    Короткі посилання on.soundcloud.com/<код> ведуть на трек через редірект — їх не чіпаємо.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == "on.soundcloud.com":
        return None
    segments = [unquote(part) for part in parsed.path.split("/") if part]
    if not segments:
        return Notice(
            "Це не окремий трек",
            f"Посилання веде на головну сторінку SoundCloud. Відкрийте потрібний трек і скопіюйте посилання з його сторінки. {_TRACK_LIKE}",
        )
    root = segments[0].lower()
    if root in _SOUNDCLOUD_RESERVED_ROOTS:
        what = "сторінка Discover" if root == "discover" else "сторінка SoundCloud"
        return Notice(
            "Це не окремий трек",
            f"Це {what}, а не окремий трек. Відкрийте потрібний трек і скопіюйте посилання з його сторінки. {_TRACK_LIKE}",
        )
    if len(segments) > 1 and segments[1].lower() in _SOUNDCLOUD_COLLECTION_SEGMENTS:
        return Notice(
            "Це не окремий трек",
            "Посилання веде на набір треків (плейлист чи альбом). Вставте посилання на окремий трек SoundCloud.",
        )
    if len(segments) == 1:
        return Notice(
            "Це не окремий трек",
            f"Посилання веде на сторінку виконавця. Відкрийте потрібний трек і скопіюйте посилання з його сторінки. {_TRACK_LIKE}",
        )
    return None
