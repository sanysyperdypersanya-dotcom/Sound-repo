from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from sound2mp3 import convert
from sound2mp3.convert import build_encode_command, encode_to_mp3, find_ffmpeg
from sound2mp3.errors import Cancelled, UserError


def _probe(ffmpeg: str, path: Path) -> str:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        capture_output=True,
    )
    return result.stderr.decode("utf-8", "replace")


def test_find_ffmpeg_prefers_env_override(tmp_path: Path, monkeypatch) -> None:
    fake = tmp_path / "my-ffmpeg.exe"
    fake.write_bytes(b"")
    monkeypatch.setenv("SOUND2MP3_FFMPEG", str(fake))
    assert find_ffmpeg() == str(fake)


def test_find_ffmpeg_finds_bundled_imageio_binary(monkeypatch) -> None:
    monkeypatch.delenv("SOUND2MP3_FFMPEG", raising=False)
    exe = find_ffmpeg()
    assert Path(exe).is_file()


def test_build_encode_command_uses_320k_cbr_and_metadata(tmp_path: Path) -> None:
    cmd = build_encode_command("ffmpeg", tmp_path / "in.flac", tmp_path / "out.mp3", {"title": "Назва", "artist": "Виконавець"})
    assert cmd[0] == "ffmpeg"
    assert cmd[cmd.index("-c:a") + 1] == "libmp3lame"
    assert cmd[cmd.index("-b:a") + 1] == "320k"
    assert "-map_metadata" in cmd
    assert "title=Назва" in cmd
    assert "artist=Виконавець" in cmd
    assert cmd[-1].endswith("out.mp3")


def test_encode_wav_to_mp3_320k(tmp_path: Path, media) -> None:
    ffmpeg = find_ffmpeg()
    out = tmp_path / "out.mp3"
    encode_to_mp3(media["sine"], out, cancel=threading.Event(), ffmpeg=ffmpeg)
    assert out.is_file() and out.stat().st_size > 1000

    info = _probe(ffmpeg, out)
    assert "Audio: mp3" in info
    assert "320 kb/s" in info
    assert "Duration: 00:00:00" in info
    assert out.read_bytes()[:3] == b"ID3"


def test_encode_preserves_source_tags_and_applies_overrides(tmp_path: Path, media) -> None:
    ffmpeg = find_ffmpeg()
    out = tmp_path / "tagged.mp3"
    encode_to_mp3(media["tagged_flac"], out, cancel=threading.Event(), ffmpeg=ffmpeg)
    info = _probe(ffmpeg, out)
    assert "title           : Тестова назва" in info
    assert "artist          : Тестовий виконавець" in info
    assert "album           : Тестовий альбом" in info

    overridden = tmp_path / "overridden.mp3"
    encode_to_mp3(
        media["tagged_flac"], overridden, cancel=threading.Event(), ffmpeg=ffmpeg,
        metadata={"title": "Нова назва", "artist": "Новий виконавець"},
    )
    info = _probe(ffmpeg, overridden)
    assert "title           : Нова назва" in info
    assert "artist          : Новий виконавець" in info
    assert "album           : Тестовий альбом" in info


def test_encode_bad_file_raises_with_details(tmp_path: Path, media) -> None:
    out = tmp_path / "bad.mp3"
    with pytest.raises(UserError) as excinfo:
        encode_to_mp3(media["bad_mp3"], out, cancel=threading.Event(), ffmpeg=find_ffmpeg())
    assert excinfo.value.title == "Не вдалося конвертувати файл"
    assert "Не вдалося конвертувати файл" in excinfo.value.message
    assert excinfo.value.details
    assert not out.exists()


def test_encode_missing_ffmpeg_reports_clear_error(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SOUND2MP3_FFMPEG", str(tmp_path / "nope.exe"))
    monkeypatch.setattr(convert, "project_root", lambda: tmp_path)
    monkeypatch.setattr(convert.shutil, "which", lambda name: None)
    monkeypatch.setattr(convert.sys, "frozen", False, raising=False)

    def boom():
        raise RuntimeError("no imageio")

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", type("Mod", (), {"get_ffmpeg_exe": staticmethod(boom)}))
    with pytest.raises(UserError) as excinfo:
        find_ffmpeg()
    assert excinfo.value.title == "Немає FFmpeg"


def test_encode_cancel_kills_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    """Перевіряємо скасування під час кодування без залежності від швидкості ffmpeg."""
    class FakeStdin:
        pass

    class FakeProc:
        def __init__(self) -> None:
            self.returncode = None
            self.killed = False

        def poll(self):
            return self.returncode

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

        def wait(self, timeout=None):
            return self.returncode

    fake = FakeProc()
    monkeypatch.setattr(convert.subprocess, "Popen", lambda *a, **k: fake)

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        encode_to_mp3(tmp_path / "in.wav", tmp_path / "out.mp3", cancel=cancel, ffmpeg="ffmpeg")
    assert fake.killed


def test_encode_ffmpeg_nonzero_exit_is_user_error(tmp_path: Path, monkeypatch) -> None:
    import io

    class FakeProc:
        returncode = 1

        def poll(self):
            return self.returncode

    def fake_popen(cmd, **kwargs):
        kwargs["stderr"].write(b"Invalid data found when processing input")
        return FakeProc()

    monkeypatch.setattr(convert.subprocess, "Popen", fake_popen)
    with pytest.raises(UserError) as excinfo:
        encode_to_mp3(tmp_path / "in.wav", tmp_path / "out.mp3", cancel=threading.Event(), ffmpeg="ffmpeg")
    assert "Не вдалося конвертувати файл" in excinfo.value.message
    assert "Invalid data found" in excinfo.value.details


def test_encode_no_audio_stream_message(tmp_path: Path, monkeypatch) -> None:
    class FakeProc:
        returncode = 1

        def poll(self):
            return self.returncode

    def fake_popen(cmd, **kwargs):
        kwargs["stderr"].write(b"Output file does not contain any stream")
        return FakeProc()

    monkeypatch.setattr(convert.subprocess, "Popen", fake_popen)
    with pytest.raises(UserError) as excinfo:
        encode_to_mp3(tmp_path / "in.wav", tmp_path / "out.mp3", cancel=threading.Event(), ffmpeg="ffmpeg")
    assert excinfo.value.message == "У цьому файлі немає аудіодоріжки."
