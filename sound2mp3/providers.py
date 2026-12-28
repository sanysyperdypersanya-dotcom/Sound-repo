"""Розпізнавання посилань і чесні повідомлення для сервісів без завантаження."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from .errors import Notice

INVALID_MESSAGE = (
    "Це не схоже на посилання. Вставте повну адресу, що починається з https://"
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
    kind: str  # soundcloud | spotify | youtube_music | youtube | direct
    url: str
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
