"""Локальний HTTP-сервер: статичний інтерфейс і невеликий JSON API."""

from __future__ import annotations

import json
import mimetypes
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .config import Settings, display_folder
from .helper import run_helper
from .pipeline import Pipeline
from .soundcloud import SoundCloud

WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_BODY = 64 * 1024
MAX_URL_LENGTH = 4096

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'"
)


@dataclass
class AppContext:
    settings: Settings
    pipeline: Pipeline
    soundcloud: SoundCloud

    def snapshot(self) -> dict:
        folder = Path(self.settings.output_dir)
        return {
            "job": self.pipeline.status(),
            "soundcloud": self.soundcloud.status(),
            "folder": str(folder),
            "folder_display": display_folder(folder),
        }


def reveal_in_file_manager(path: Path, *, select: bool = True) -> bool:
    """Відкриває Провідник (або аналог) і, якщо можливо, виділяє файл."""
    try:
        if os.name == "nt":
            if select and path.is_file():
                subprocess.Popen(f'explorer /select,"{path}"')
            else:
                subprocess.Popen(["explorer", str(path)])
        elif sys.platform == "darwin":
            args = ["open", "-R", str(path)] if select and path.is_file() else ["open", str(path)]
            subprocess.Popen(args)
        else:
            target = path if path.is_dir() else path.parent
            subprocess.Popen(["xdg-open", str(target)])
        return True
    except OSError:
        return False


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, context: AppContext) -> None:
        self.context = context
        super().__init__(address, handler)


class Handler(BaseHTTPRequestHandler):
    server: AppServer
    protocol_version = "HTTP/1.1"
    timeout = 120

    # ------------------------------------------------------------ інфраструктура

    def log_message(self, fmt: str, *args) -> None:  # тихо, без спаму в консоль
        return

    def _send_bytes(self, status: int, data: bytes, content_type: str, extra: dict | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, data, "application/json; charset=utf-8")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        port = self.server.server_port
        return origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY:
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    # ------------------------------------------------------------ GET

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/status":
            self._send_json(200, self.server.context.snapshot())
            return
        if path.startswith("/api/"):
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        self._serve_static(path)

    def _serve_static(self, path: str) -> None:
        relative = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (WEB_DIR / relative).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            self._send_json(404, {"error": "not found"})
            return
        if not target.is_file():
            self._send_json(404, {"error": "not found"})
            return
        content_type = STATIC_TYPES.get(target.suffix.lower()) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        extra = {"Content-Security-Policy": CSP} if content_type.startswith("text/html") else None
        try:
            data = target.read_bytes()
        except OSError:
            self._send_json(404, {"error": "not found"})
            return
        self._send_bytes(200, data, content_type, extra)

    # ------------------------------------------------------------ POST

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        if not self._origin_ok():
            self._send_json(403, {"ok": False, "error": "forbidden"})
            return
        body = self._read_json()
        if body is None:
            self._send_json(400, {"ok": False, "error": "bad request"})
            return
        try:
            self._dispatch_post(path, body)
        except Exception as exc:  # noqa: BLE001 — сервер не має падати від одного запиту
            self._send_json(500, {"ok": False, "error": "internal", "message": f"{type(exc).__name__}: {exc}"})

    def _dispatch_post(self, path: str, body: dict) -> None:
        ctx = self.server.context
        if path == "/api/convert":
            url = body.get("url")
            if not isinstance(url, str) or len(url) > MAX_URL_LENGTH:
                self._send_json(200, {
                    "accepted": False, "kind": "invalid",
                    "message": "Це не схоже на посилання. Вставте повну адресу, що починається з https://",
                })
                return
            self._send_json(200, ctx.pipeline.start(url))
            return
        if path == "/api/cancel":
            self._send_json(200, {"ok": ctx.pipeline.cancel()})
            return
        if path == "/api/reset":
            self._send_json(200, {"ok": ctx.pipeline.reset()})
            return
        if path == "/api/open-folder":
            self._send_json(200, {"ok": self._open_output()})
            return
        if path == "/api/choose-folder":
            self._send_json(200, self._choose_folder())
            return
        if path == "/api/paste":
            self._send_json(200, {"text": run_helper("paste", timeout=15)})
            return
        if path == "/api/soundcloud/login":
            self._send_json(200, ctx.soundcloud.begin_login())
            return
        if path == "/api/soundcloud/logout":
            ctx.soundcloud.logout()
            self._send_json(200, {"ok": True})
            return
        self._send_json(404, {"ok": False, "error": "not found"})

    def _open_output(self) -> bool:
        ctx = self.server.context
        job = ctx.pipeline.status()
        if job.get("state") == "done" and job.get("path"):
            candidate = Path(job["path"])
            if candidate.is_file():
                return reveal_in_file_manager(candidate, select=True)
        folder = Path(ctx.settings.output_dir)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        return reveal_in_file_manager(folder, select=False)

    def _choose_folder(self) -> dict:
        ctx = self.server.context
        chosen = run_helper("pick-folder", str(ctx.settings.output_dir), timeout=600)
        if not chosen:
            return {"ok": False, "cancelled": True}
        path = Path(chosen)
        if not path.is_dir():
            return {"ok": False, "message": "Цю теку не знайдено."}
        ctx.settings.save_output_dir(path)
        return {"ok": True, "folder": str(path), "folder_display": display_folder(path)}


def create_server(context: AppContext) -> AppServer:
    return AppServer(("127.0.0.1", 0), Handler, context)


def start_server(context: AppContext) -> tuple[AppServer, int]:
    server = create_server(context)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.2},
        daemon=True, name="sound2mp3-http",
    )
    thread.start()
    return server, server.server_address[1]
