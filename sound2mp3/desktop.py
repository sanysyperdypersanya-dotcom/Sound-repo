"""Запуск застосунку: локальний сервер + вікно WebView2 (або браузер)."""

from __future__ import annotations

import sys
import time
import webbrowser
from pathlib import Path

from .config import Settings, load_settings
from .pipeline import Pipeline
from .server import AppContext, start_server
from .soundcloud import SoundCloud

WINDOW_TITLE = "Sound2MP3"
WINDOW_SIZE = (460, 560)
WINDOW_MIN_SIZE = (400, 500)


def build_context(settings: Settings | None = None) -> AppContext:
    settings = settings or load_settings()
    try:
        Path(settings.output_dir).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    soundcloud = SoundCloud(settings)
    pipeline = Pipeline(settings, soundcloud)
    return AppContext(settings=settings, pipeline=pipeline, soundcloud=soundcloud)


def run_app(*, browser: bool = False) -> int:
    context = build_context()
    server, port = start_server(context)
    url = f"http://127.0.0.1:{port}/"

    if not browser:
        try:
            import webview

            webview.create_window(
                WINDOW_TITLE,
                url,
                width=WINDOW_SIZE[0],
                height=WINDOW_SIZE[1],
                min_size=WINDOW_MIN_SIZE,
                background_color="#0F172A",
                text_select=True,
            )
            webview.start()
            context.pipeline.cancel()
        except Exception as exc:  # noqa: BLE001 — без вікна відкриваємо браузер
            print(f"Вікно застосунку недоступне ({exc}); відкриваю в браузері…", file=sys.stderr)
        else:
            server.shutdown()
            server.server_close()
            return 0

    if not webbrowser.open(url):
        print(f"Відкрийте в браузері: {url}", file=sys.stderr)
    print(f"Sound2MP3 працює тут: {url}\nНатисніть Ctrl+C, щоб закрити.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        context.pipeline.cancel()
        server.shutdown()
        server.server_close()
    return 0
