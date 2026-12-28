from __future__ import annotations

import pytest

from sound2mp3.errors import Notice
from sound2mp3.providers import (
    INVALID_MESSAGE,
    classify,
    normalize_url,
    service_notice,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://example.com/song.mp3", "https://example.com/song.mp3"),
        ("  http://example.com/a.wav  ", "http://example.com/a.wav"),
        ("example.com/song.mp3", "https://example.com/song.mp3"),
        ("soundcloud.com/artist/track", "https://soundcloud.com/artist/track"),
        ("https://example.com/song.mp3#fragment", "https://example.com/song.mp3"),
        ("https://example.com/song.mp3?x=1", "https://example.com/song.mp3?x=1"),
        ("«https://example.com/a.mp3»", "https://example.com/a.mp3"),
        ("localhost:8000/a.mp3", None),
        ("http://localhost:8000/a.mp3", "http://localhost:8000/a.mp3"),
    ],
)
def test_normalize_url_accepts(raw: str, expected: str | None) -> None:
    assert normalize_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "просто текст",
        "ftp://example.com/song.mp3",
        "file:///C:/song.mp3",
        "javascript:alert(1)",
        "https://",
        "https://example.com/song one.mp3",
        "not a url at all",
        "https://example.com/song.mp3\nsecond line",
        "mailto:someone@example.com",
    ],
)
def test_normalize_url_rejects(raw: str) -> None:
    assert normalize_url(raw) is None


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://soundcloud.com/artist/track", "soundcloud"),
        ("https://www.soundcloud.com/artist/track", "soundcloud"),
        ("https://m.soundcloud.com/artist/track", "soundcloud"),
        ("https://on.soundcloud.com/abc123", "soundcloud"),
        ("https://open.spotify.com/track/123", "spotify"),
        ("https://spotify.link/abc", "spotify"),
        ("https://music.youtube.com/watch?v=abc", "youtube_music"),
        ("https://www.youtube.com/watch?v=abc", "youtube"),
        ("https://youtu.be/abc", "youtube"),
        ("https://example.com/song.mp3", "direct"),
        ("https://notsoundcloud.com/track", "direct"),
        ("https://soundcloud.com.evil.example/track", "direct"),
    ],
)
def test_classify(url: str, kind: str) -> None:
    assert classify(url).kind == kind


@pytest.mark.parametrize(
    ("kind", "name"),
    [("spotify", "Spotify"), ("youtube_music", "YouTube Music"), ("youtube", "YouTube")],
)
def test_service_notice_is_honest_and_specific(kind: str, name: str) -> None:
    notice = service_notice(kind)
    assert isinstance(notice, Notice)
    assert f"{name} не дає завантажити аудіо." in notice.message
    assert "пряме посилання на аудіофайл" in notice.message
    assert "SoundCloud" in notice.message


def test_service_notice_unknown_kind() -> None:
    notice = service_notice("other")
    assert "Цей сервіс не дає завантажити аудіо." in notice.message


def test_invalid_message_matches_ui_copy() -> None:
    assert INVALID_MESSAGE == "Це не схоже на посилання. Вставте повну адресу, що починається з https://"
