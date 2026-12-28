from __future__ import annotations

import os

import pytest

from sound2mp3.errors import Notice
from sound2mp3.providers import (
    INVALID_MESSAGE,
    classify,
    looks_like_soundcloud_track,
    normalize_local_path,
    normalize_url,
    service_notice,
    soundcloud_page_notice,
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
    assert INVALID_MESSAGE == (
        "Це не схоже на посилання чи шлях до файлу. Вставте повну адресу (https://…) "
        "або повний шлях на кшталт C:\\Музика\\трек.flac"
    )
    assert "не схоже на посилання" in INVALID_MESSAGE


# ------------------------------------------------------------ normalize_local_path

windows_only = pytest.mark.skipif(os.name != "nt", reason="шляхи Windows")


@windows_only
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (r"C:\Music\track.wav", r"C:\Music\track.wav"),
        (r"C:/Music/track.flac", r"C:\Music\track.flac"),
        (r'"C:\Music\My Track.wav"', r"C:\Music\My Track.wav"),
        ("  «C:\\Music\\Пісня.ogg»  ", r"C:\Music\Пісня.ogg"),
        (r"\\server\share\track.mp3", r"\\server\share\track.mp3"),
        ("//server/share/track.mp3", r"\\server\share\track.mp3"),
        ("file:///C:/Music/My%20Track.wav", r"C:\Music\My Track.wav"),
        ("file://localhost/C:/Music/track.wav", r"C:\Music\track.wav"),
    ],
)
def test_normalize_local_path_accepts_windows_paths(raw: str, expected: str) -> None:
    assert normalize_local_path(raw) == expected


@pytest.mark.skipif(os.name == "nt", reason="POSIX-шляхи")
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/home/user/track.wav", "/home/user/track.wav"),
        ('"/home/user/My Track.flac"', "/home/user/My Track.flac"),
        ("file:///home/user/track.ogg", "/home/user/track.ogg"),
    ],
)
def test_normalize_local_path_accepts_posix_paths(raw: str, expected: str) -> None:
    assert normalize_local_path(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "просто текст",
        "track.wav",
        "./track.wav",
        r"..\track.wav",
        r"C:track.wav",
        r"\Music\track.wav",
        "https://example.com/track.wav",
        "ftp://example.com/a.mp3",
        "javascript:alert(1)",
        "file://server/share/a.wav",
        "file:",
        "data:audio/wav;base64,AAAA",
        "C:\\Music\\bad\nname.wav",
    ],
)
def test_normalize_local_path_rejects_non_paths(raw: str) -> None:
    assert normalize_local_path(raw) is None


# --------------------------------------------------------- soundcloud_page_notice


@pytest.mark.parametrize(
    "url",
    [
        "https://soundcloud.com/artist/track",
        "https://www.soundcloud.com/artist/track",
        "https://m.soundcloud.com/artist/track/",
        "https://soundcloud.com/artist/track?si=abc123&utm_source=clipboard",
        "https://soundcloud.com/artist/track/s-AbCdEf",  # приватне (секретне) посилання на трек
        "https://on.soundcloud.com/abc123",  # коротке посилання-редірект
        "https://on.soundcloud.com/abc123/extra",
    ],
)
def test_soundcloud_page_notice_skips_real_track_links(url: str) -> None:
    assert soundcloud_page_notice(url) is None


@pytest.mark.parametrize(
    ("url", "fragment"),
    [
        ("https://soundcloud.com/discover/sets/charts-top:all-music", "сторінка Discover"),
        ("https://soundcloud.com/discover/sets/electronic", "сторінка Discover"),
        ("https://soundcloud.com/discover", "сторінка Discover"),
        ("https://soundcloud.com/you/tracks", "сторінка SoundCloud"),
        ("https://soundcloud.com/you/likes", "сторінка SoundCloud"),
        ("https://soundcloud.com/you/sets", "сторінка SoundCloud"),
        ("https://soundcloud.com/stream", "сторінка SoundCloud"),
        ("https://soundcloud.com/search?q=jazz", "сторінка SoundCloud"),
        ("https://soundcloud.com/upload", "сторінка SoundCloud"),
        ("https://soundcloud.com/charts/top", "сторінка SoundCloud"),
        ("https://soundcloud.com/messages", "сторінка SoundCloud"),
        ("https://soundcloud.com/notifications", "сторінка SoundCloud"),
        ("https://soundcloud.com/settings", "сторінка SoundCloud"),
        ("https://soundcloud.com/artist/sets/my-playlist", "набір треків"),
        ("https://soundcloud.com/artist/albums/my-album", "набір треків"),
        ("https://soundcloud.com/artist", "сторінку виконавця"),
        ("https://m.soundcloud.com/artist", "сторінку виконавця"),
        ("https://soundcloud.com/", "головну сторінку"),
    ],
)
def test_soundcloud_page_notice_explains_non_track_pages(url: str, fragment: str) -> None:
    notice = soundcloud_page_notice(url)
    assert isinstance(notice, Notice)
    assert notice.title == "Це не окремий трек"
    assert fragment in notice.message
    assert "soundcloud.com/виконавець/назва" in notice.message or fragment == "набір треків"


@pytest.mark.parametrize(
    "url",
    [
        "https://soundcloud.com/artist/track",
        "https://www.soundcloud.com/artist/track",
        "https://m.soundcloud.com/artist/track/",
        "https://soundcloud.com/artist/track?si=abc&utm_source=clipboard",
        "https://soundcloud.com/artist/track/s-AbCdEf",
    ],
)
def test_looks_like_soundcloud_track_accepts_track_pages(url: str) -> None:
    assert looks_like_soundcloud_track(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://soundcloud.com/artist",
        "https://soundcloud.com/artist/sets/playlist",
        "https://soundcloud.com/artist/albums/album",
        "https://soundcloud.com/discover/sets/charts-top:all-music",
        "https://soundcloud.com/you/likes",
        "https://soundcloud.com/",
        "https://on.soundcloud.com/M2wbpfnfuA90k39BkI",
        "https://example.com/artist/track",
    ],
)
def test_looks_like_soundcloud_track_rejects_other_links(url: str) -> None:
    assert looks_like_soundcloud_track(url) is False

