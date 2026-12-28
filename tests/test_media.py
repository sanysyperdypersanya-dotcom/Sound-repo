from __future__ import annotations

from pathlib import Path

import pytest

from sound2mp3.media import (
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


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("audio/mpeg", ".mp3"),
        ("audio/mp3; charset=binary", ".mp3"),
        ("audio/x-wav", ".wav"),
        ("audio/flac", ".flac"),
        ("APPLICATION/OGG", ".ogg"),
        ("audio/mp4", ".m4a"),
        ("text/html", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_ext_from_content_type(content_type: str | None, expected: str) -> None:
    assert ext_from_content_type(content_type) == expected


def test_content_type_classification() -> None:
    assert is_audio_content_type("audio/mpeg")
    assert is_audio_content_type("Audio/Wav; charset=utf-8")
    assert is_audio_content_type("application/ogg")
    assert not is_audio_content_type("text/html")
    assert not is_audio_content_type("")
    assert not is_audio_content_type(None)
    assert is_generic_content_type("application/octet-stream")
    assert is_generic_content_type("binary/octet-stream; foo=bar")
    assert is_generic_content_type(None)
    assert not is_generic_content_type("audio/mpeg")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/a/song.mp3", True),
        ("https://example.com/a/song.WAV?x=1", True),
        ("https://example.com/a/song.flac#x", True),
        ("https://example.com/a/song", False),
        ("https://example.com/a/song.mp3.html", False),
        ("C:/music/song.ogg", True),
        (None, False),
        ("", False),
    ],
)
def test_has_audio_extension(url: str | None, expected: bool) -> None:
    assert has_audio_extension(url) is expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/a/My%20Song.mp3", "My Song.mp3"),
        ("https://example.com/a/song.mp3?dl=1", "song.mp3"),
        ("https://example.com/a/", "a"),
        ("https://example.com", ""),
    ],
)
def test_filename_from_url(url: str, expected: str) -> None:
    assert filename_from_url(url) == expected


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ('attachment; filename="song.wav"', "song.wav"),
        ("attachment; filename=song.wav", "song.wav"),
        ("attachment; filename*=UTF-8''%D0%9F%D1%96%D1%81%D0%BD%D1%8F.wav", "Пісня.wav"),
        ("attachment; filename=\"fallback.wav\"; filename*=utf-8''%D0%9F%D1%96%D1%81%D0%BD%D1%8F.wav", "Пісня.wav"),
        ("inline", None),
        (None, None),
        ("", None),
    ],
)
def test_filename_from_disposition(header: str | None, expected: str | None) -> None:
    assert filename_from_disposition(header) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('a<b>c:d"e/f\\g|h?i*j', "a b c d e f g h i j"),
        ("  spaced   name  ", "spaced name"),
        ("dots...", "dots"),
        ("CON", "_CON"),
        ("com1.txt", "_com1.txt"),
        ("", "track"),
        ("   ", "track"),
        ("...", "track"),
    ],
)
def test_clean_name(raw: str, expected: str) -> None:
    assert clean_name(raw) == expected


def test_clean_name_truncates_and_keeps_fallback() -> None:
    assert len(clean_name("x" * 300)) == 120
    assert clean_name("???", fallback="fallback") == "fallback"
    assert clean_name("x" * 130, max_len=10) == "x" * 10


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        ("Daft_Punk_-_One_More_Time", "Daft Punk - One More Time"),
        ("my_song___", "my song"),
        ("Пісня", "Пісня"),
        ("", ""),
    ],
)
def test_humanize(stem: str, expected: str) -> None:
    assert humanize(stem) == expected


def test_unique_path_collisions(tmp_path: Path) -> None:
    first = unique_path(tmp_path, "Пісня")
    assert first == tmp_path / "Пісня.mp3"
    first.write_bytes(b"1")
    second = unique_path(tmp_path, "Пісня")
    assert second == tmp_path / "Пісня (2).mp3"
    second.write_bytes(b"2")
    (tmp_path / "Пісня (3).mp3").write_bytes(b"3")
    assert unique_path(tmp_path, "Пісня") == tmp_path / "Пісня (4).mp3"


def test_looks_like_mp3(tmp_path: Path) -> None:
    id3 = tmp_path / "id3.bin"
    id3.write_bytes(b"ID3\x04\x00\x00")
    frame = tmp_path / "frame.bin"
    frame.write_bytes(b"\xff\xfb\x90\x00")
    text = tmp_path / "text.bin"
    text.write_bytes(b"<html>")
    tiny = tmp_path / "tiny.bin"
    tiny.write_bytes(b"\xff")
    assert looks_like_mp3(id3)
    assert looks_like_mp3(frame)
    assert not looks_like_mp3(text)
    assert not looks_like_mp3(tiny)
    assert not looks_like_mp3(tmp_path / "missing.bin")
