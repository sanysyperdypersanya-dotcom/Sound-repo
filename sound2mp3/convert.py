"""Кодування в MP3 320 kbps через FFmpeg."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .config import project_root
from .errors import Cancelled, UserError

BITRATE = "320k"
MAX_CONVERT_SECONDS = 20 * 60

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ffmpeg() -> str:
    """Шукає ffmpeg.exe: змінна середовища → поруч із програмою → imageio-ffmpeg → PATH."""
    env = os.environ.get("SOUND2MP3_FFMPEG")
    if env and Path(env).is_file():
        return env

    roots: list[Path] = []
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    roots.extend([project_root(), Path(__file__).resolve().parent])
    for root in roots:
        for name in ("ffmpeg.exe", "ffmpeg"):
            candidate = root / name
            if candidate.is_file():
                return str(candidate)

    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass

    which = shutil.which("ffmpeg")
    if which:
        return which
    raise UserError(
        "Не знайдено FFmpeg. Встановіть його або покладіть ffmpeg.exe поруч із програмою.",
        title="Немає FFmpeg",
    )


def build_encode_command(
    ffmpeg: str,
    src: Path,
    dst: Path,
    metadata: dict[str, str] | None = None,
) -> list[str]:
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-nostdin",
        "-y",
        "-i", str(src),
        "-map", "0:a:0",
        "-map_metadata", "0",
        "-c:a", "libmp3lame",
        "-b:a", BITRATE,
        "-id3v2_version", "3",
        "-f", "mp3",
    ]
    for key, value in (metadata or {}).items():
        if value:
            cmd += ["-metadata", f"{key}={value}"]
    cmd.append(str(dst))
    return cmd


def encode_to_mp3(
    src: Path,
    dst: Path,
    *,
    cancel: threading.Event,
    metadata: dict[str, str] | None = None,
    ffmpeg: str | None = None,
) -> None:
    """Кодує src у MP3 320 kbps. dst — тимчасовий файл, який створює ця функція."""
    exe = ffmpeg or find_ffmpeg()
    cmd = build_encode_command(exe, src, dst, metadata)
    deadline = time.monotonic() + MAX_CONVERT_SECONDS

    with tempfile.TemporaryFile() as err_file:
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err_file,
                creationflags=_NO_WINDOW,
            )
        except OSError as exc:
            raise UserError(
                "Не вдалося запустити FFmpeg. Перевірте, що він установлений і працює.",
                title="Не вдалося конвертувати файл",
                details=f"{type(exc).__name__}: {exc}",
            ) from None

        try:
            while proc.poll() is None:
                if cancel.is_set():
                    proc.kill()
                    proc.wait()
                    raise Cancelled()
                if time.monotonic() > deadline:
                    proc.kill()
                    proc.wait()
                    raise UserError(
                        "Конвертація триває занадто довго. Спробуйте коротший файл.",
                        title="Не вдалося конвертувати файл",
                    )
                time.sleep(0.05)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

        err_file.seek(0)
        stderr = err_file.read().decode("utf-8", "replace").strip()

    if proc.returncode != 0:
        lowered = stderr.lower()
        if "matches no streams" in lowered or "does not contain any stream" in lowered:
            message = "У цьому файлі немає аудіодоріжки."
        else:
            message = (
                "Не вдалося конвертувати файл. "
                "Можливо, формат пошкоджений або не підтримується."
            )
        raise UserError(
            message,
            title="Не вдалося конвертувати файл",
            details=stderr[-2000:],
        )
    if not dst.is_file() or dst.stat().st_size == 0:
        raise UserError(
            "FFmpeg не створив файл MP3. Спробуйте ще раз.",
            title="Не вдалося конвертувати файл",
            details=stderr[-2000:],
        )
