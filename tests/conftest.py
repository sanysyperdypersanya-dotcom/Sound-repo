"""Спільні фікстури: локальний HTTP-сервер із тестовими аудіофайлами."""

from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import pytest

from sound2mp3.config import Settings
from sound2mp3.convert import find_ffmpeg

CONTENT_TYPES = {
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".html": "text/html; charset=utf-8",
}


def write_wav(path: Path, seconds: float = 0.6, freq: float = 440.0, rate: int = 44100, channels: int = 1) -> None:
    frames = bytearray()
    total = int(rate * seconds)
    for i in range(total):
        sample = int(12000 * math.sin(2 * math.pi * freq * i / rate))
        frame = struct.pack("<h", sample) * channels
        frames += frame
    with wave.open(str(path), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(bytes(frames))


@pytest.fixture(scope="session")
def media(tmp_path_factory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("media")
    sine = folder / "sine.wav"
    write_wav(sine, seconds=0.6, freq=440.0)
    write_wav(folder / "My Track.wav", seconds=0.5, freq=660.0)
    shutil.copyfile(sine, folder / "Пісня.wav")
    shutil.copyfile(sine, folder / "track.flac.wav")

    ffmpeg = find_ffmpeg()
    tagged = folder / "tagged.flac"
    result = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(sine),
            "-metadata", "title=Тестова назва",
            "-metadata", "artist=Тестовий виконавець",
            "-metadata", "album=Тестовий альбом",
            "-c:a", "flac", "-f", "flac", str(tagged),
        ],
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")

    fake_mp3 = folder / "fake.mp3"
    fake_mp3.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00" + bytes(range(256)) * 8)
    (folder / "bad.mp3").write_bytes(b"<html>this is not audio</html>")
    (folder / "page.html").write_text("<!doctype html><title>page</title><p>hello</p>", encoding="utf-8")
    return {
        "sine": sine,
        "my_track": folder / "My Track.wav",
        "pisnya": folder / "Пісня.wav",
        "tagged_flac": tagged,
        "fake_mp3": fake_mp3,
        "bad_mp3": folder / "bad.mp3",
        "page": folder / "page.html",
    }


class _FixtureServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:  # noqa: D401
        # Клієнт (наш конвеєр) міг перервати завантаження — це нормально для тестів.
        return


class FixtureServer:
    def __init__(self, media: dict[str, Path], slow_bytes: int = 0, slow_delay: float = 0.0) -> None:
        self.media = {path.name: path for path in media.values()}
        self.records: list[tuple[str, str | None, str]] = []
        self.lock = threading.Lock()
        self.slow_chunk = 16384
        self.slow_count = 100
        self.slow_delay = 0.03
        server = _FixtureServer(("127.0.0.1", 0), _make_handler(self))
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    @property
    def base(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def url(self, path: str) -> str:
        return self.base + quote(path, safe="/%?=&")

    def record(self, route: str, headers, note: str = "") -> None:
        with self.lock:
            self.records.append((route, headers.get("Authorization"), note))

    def records_for(self, route: str, note: str | None = None) -> list[tuple[str, str | None, str]]:
        with self.lock:
            return [
                item for item in self.records
                if item[0] == route and (note is None or item[2] == note)
            ]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def _make_handler(fx: FixtureServer):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Sound2MP3Fixture/1.0"
        protocol_version = "HTTP/1.0"

        def log_message(self, fmt, *args) -> None:
            return

        # ------------------------------------------------------------ помічники

        def _head(self, code: int, ctype: str | None, length: int | None, extra: dict | None = None) -> None:
            self.send_response(code)
            if ctype is not None:
                self.send_header("Content-Type", ctype)
            if length is not None:
                self.send_header("Content-Length", str(length))
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()

        def _body(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self._head(code, ctype, len(body), extra)
            if body and self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    pass

        def _text(self, code: int, text: str, ctype: str = "text/plain; charset=utf-8", extra: dict | None = None) -> None:
            self._body(code, text.encode("utf-8"), ctype, extra)

        def _redirect(self, location: str) -> None:
            self._head(302, "text/plain; charset=utf-8", 0, {"Location": location})
            self.close_connection = True

        def _send_media(self, name: str, ctype: str | None) -> None:
            path = fx.media.get(name)
            if path is None or not path.is_file():
                self._text(404, "not found")
                return
            data = path.read_bytes()
            self._body(200, data, ctype or CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream"))

        # ------------------------------------------------------------ маршрути

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            query = parse_qs(parsed.query)

            if path.startswith("/files/"):
                self._send_media(path[len("/files/"):], None)
                return
            if path.startswith("/raw/"):
                self._send_media(path[len("/raw/"):], "application/octet-stream")
                return
            if path == "/download":
                name = (query.get("name") or [""])[0]
                source = (query.get("file") or ["My Track.wav"])[0]
                if source not in fx.media:
                    self._text(404, "not found")
                    return
                data = fx.media[source].read_bytes()
                disposition = f"attachment; filename=\"fallback.wav\"; filename*=UTF-8''{quote(name)}"
                self._body(200, data, "audio/wav", {"Content-Disposition": disposition})
                return
            if path.startswith("/redirect/"):
                target = path[len("/redirect/"):]
                self._redirect("/files/" + quote(target))
                return
            if path == "/redirect-auth":
                fx.record("auth-redirect", self.headers, "redirect")
                self._redirect("/auth-target.wav")
                return
            if path == "/auth-target.wav":
                fx.record("auth-target", self.headers, "target")
                self._send_media("sine.wav", "audio/wav")
                return
            if path == "/sc-track":
                fx.record("sc-track", self.headers, "first")
                if self.headers.get("Authorization") != "OAuth test-token":
                    self._text(401, "unauthorized")
                    return
                self._redirect("/sc-file.wav")
                return
            if path == "/sc-file.wav":
                fx.record("sc-file.wav", self.headers, "second")
                self._send_media("sine.wav", "audio/wav")
                return
            if path == "/no-length.wav":
                data = fx.media["sine.wav"].read_bytes()
                self._head(200, "audio/wav", None)
                self.close_connection = True
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    pass
                return
            if path == "/slow.wav":
                chunk = b"\x00\x01" * (fx.slow_chunk // 2)
                total = fx.slow_chunk * fx.slow_count
                self._head(200, "audio/wav", total)
                self.close_connection = True
                try:
                    for _ in range(fx.slow_count):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        time.sleep(fx.slow_delay)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                    pass
                return
            if path == "/empty.wav":
                self._head(200, "audio/wav", 0)
                return
            if path == "/html":
                self._text(200, "<!doctype html><html><body><h1>Hello</h1></body></html>", "text/html; charset=utf-8")
                return
            if path == "/json":
                self._text(200, json.dumps({"hello": "world"}), "application/json")
                return
            if path == "/403":
                self._text(403, "forbidden")
                return
            if path == "/500":
                self._text(500, "server error")
                return
            if path == "/404":
                self._text(404, "not found")
                return
            self._text(404, "not found")

    return Handler


@pytest.fixture(scope="session")
def fixture_server(media):
    server = FixtureServer(media)
    yield server
    server.close()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        output_dir=tmp_path / "out",
        settings_file=tmp_path / "settings.json",
    )


def offline_opener(request, timeout=30):
    """Опенер для тестів: жодних справжніх запитів у мережу."""
    raise OSError("offline (tests)")


class FakeSoundCloud:
    """Мінімальна заглушка SoundCloud для тестів конвеєра."""

    def __init__(
        self,
        track=None,
        state: str = "connected",
        *,
        short_target: str | None = None,
        info: dict | None = None,
    ) -> None:
        self.track = track
        self.state = state
        self.short_target = short_target
        self.info = info
        self.resolved: list[str] = []
        self.info_requests: list[str] = []
        self.auth_calls = 0

    def status(self) -> dict:
        return {
            "state": self.state,
            "configured": self.state in ("connected", "disconnected", "pending"),
            "login_pending": self.state == "pending",
        }

    def expand_short_link(self, url: str) -> str | None:
        return self.short_target

    def public_track_info(self, url: str) -> dict | None:
        self.info_requests.append(url)
        return self.info

    def resolve(self, url: str) -> dict:
        self.resolved.append(url)
        if isinstance(self.track, BaseException):
            raise self.track
        return self.track

    def auth_headers(self) -> dict[str, str]:
        self.auth_calls += 1
        return {"Authorization": "OAuth test-token"}
