from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import offline_opener
from sound2mp3.config import Settings, display_folder
from sound2mp3.pipeline import Pipeline
from sound2mp3.providers import INVALID_MESSAGE
from sound2mp3.server import CSP, WEB_DIR, AppContext, start_server
from sound2mp3.soundcloud import SoundCloud


class Client:
    def __init__(self, base: str, port: int) -> None:
        self.base = base
        self.port = port
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def raw(self, method: str, path: str, *, body: bytes | None = None, headers: dict | None = None):
        request = urllib.request.Request(self.base + path, data=body, method=method, headers=headers or {})
        try:
            with self.opener.open(request, timeout=20) as response:
                return response.status, dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            data = exc.read()
            headers_out = dict(exc.headers.items())
            exc.close()
            return exc.code, headers_out, data

    def get(self, path: str):
        return self.raw("GET", path)

    def json(self, method: str, path: str, payload=None, *, headers: dict | None = None, raw_body: bytes | None = None):
        hdrs = {"Accept": "application/json", **(headers or {})}
        body = raw_body
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        status, response_headers, data = self.raw(method, path, body=body, headers=hdrs)
        return status, json.loads(data.decode("utf-8")), response_headers

    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
def ctx(tmp_path):
    settings = Settings(output_dir=tmp_path / "out", settings_file=tmp_path / "settings.json")
    soundcloud = SoundCloud(settings, token_path=tmp_path / "token.json", opener=offline_opener)
    pipeline = Pipeline(settings, soundcloud)
    context = AppContext(settings=settings, pipeline=pipeline, soundcloud=soundcloud)
    server, port = start_server(context)
    client = Client(f"http://127.0.0.1:{port}", port)
    try:
        yield {"client": client, "context": context, "settings": settings, "server": server, "tmp": tmp_path}
    finally:
        context.pipeline.cancel()
        context.pipeline.wait(timeout=5)
        server.shutdown()
        server.server_close()


def wait_job(client: Client, predicate, timeout: float = 25.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        status, data, _ = client.json("GET", "/api/status")
        assert status == 200
        last = data["job"]
        if predicate(last):
            return data
        time.sleep(0.03)
    raise AssertionError(f"Не дочекалися стану; останній: {last}")


# ------------------------------------------------------------------ статика


def test_index_served_with_security_headers(ctx) -> None:
    status, headers, body = ctx["client"].get("/")
    html = body.decode("utf-8")
    assert status == 200
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Content-Security-Policy"] == CSP
    assert "default-src 'self'" in CSP
    assert "unsafe-inline" not in CSP and "unsafe-eval" not in CSP
    assert '<html lang="uk">' in html
    for text in ["Sound2MP3", "Посилання на трек", "Вставити", "Отримати MP3", "Готово", "Спробувати ще раз", "Відкрити теку", "Скасувати"]:
        assert text in html
    # Статичні файли не мають CSP-заголовка (він потрібен лише для HTML).
    status_css, headers_css, body_css = ctx["client"].get("/styles.css")
    assert status_css == 200
    assert headers_css["Content-Type"] == "text/css; charset=utf-8"
    assert "Content-Security-Policy" not in headers_css
    assert "#0F172A" in body_css.decode("utf-8")
    assert "prefers-reduced-motion" in body_css.decode("utf-8")


def test_static_assets_are_served_with_correct_types(ctx) -> None:
    client = ctx["client"]
    expectations = {
        "/app.js": "text/javascript; charset=utf-8",
        "/favicon.svg": "image/svg+xml",
        "/fonts/inter-latin.woff2": "font/woff2",
        "/fonts/inter-cyrillic.woff2": "font/woff2",
        "/fonts/OFL.txt": "text/plain; charset=utf-8",
    }
    for path, content_type in expectations.items():
        status, headers, body = client.get(path)
        assert status == 200, path
        assert headers["Content-Type"] == content_type, path
        assert headers["Cache-Control"] == "no-store", path
        assert body, path


def test_index_has_no_inline_code_or_handlers() -> None:
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I), "інлайн-скрипт заборонено CSP"
    assert not re.search(r"\sstyle\s*=", html, re.I), "інлайн-стилі заборонено CSP"
    assert not re.search(r"\son[a-z]+\s*=", html, re.I), "інлайн-обробники подій заборонено CSP"
    assert "javascript:" not in html.lower()
    for asset in ["/styles.css", "/app.js", "/favicon.svg"]:
        assert asset in html
    css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
    for asset in ["/fonts/inter-latin.woff2", "/fonts/inter-cyrillic.woff2"]:
        assert asset in css
    # Кожен id, на який посилається app.js, має існувати в розмітці.
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    ids_block = re.search(r"for \(const id of \[(.*?)\]\)", js, re.S)
    assert ids_block
    ids = re.findall(r"'([^']+)'", ids_block.group(1))
    assert len(ids) > 30
    for element_id in ids:
        assert f'id="{element_id}"' in html or f"id='{element_id}'" in html, element_id


def test_unknown_routes_return_json_404(ctx) -> None:
    client = ctx["client"]
    status, data, _ = client.json("GET", "/nope")
    assert status == 404 and data == {"error": "not found"}
    for method, path in [("GET", "/api/nope"), ("POST", "/api/nope"), ("GET", "/api/convert"), ("POST", "/other")]:
        status, data, _ = client.json(method, path, payload={} if method == "POST" else None)
        assert status == 404, (method, path)
        assert data["ok"] is False


def test_path_traversal_is_blocked(ctx) -> None:
    port = ctx["client"].port
    for path in ["/../config.py", "/../../README.md", "/..%2fconfig.py", "/%2e%2e/config.py"]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", path)
        response = conn.getresponse()
        body = response.read()
        conn.close()
        assert response.status == 404, path
        assert b"SOUNDCLOUD" not in body and b"AppContext" not in body


# ------------------------------------------------------------------ API


def test_status_snapshot_shape(ctx) -> None:
    status, data, headers = ctx["client"].json("GET", "/api/status")
    assert status == 200
    assert headers["Cache-Control"] == "no-store"
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    assert data["job"] == {"state": "idle"}
    assert data["soundcloud"] == {"state": "not_configured", "configured": False, "login_pending": False}
    assert data["folder"] == str(ctx["settings"].output_dir)
    assert data["folder_display"] == display_folder(ctx["settings"].output_dir)
    assert data["folder_display"]


def test_post_origin_check(ctx) -> None:
    client = ctx["client"]
    evil = {"Origin": "https://evil.example"}
    for origin in ["https://evil.example", "null", "http://127.0.0.1:1", f"http://127.0.0.1:{client.port + 1}"]:
        status, data, _ = client.json("POST", "/api/cancel", {}, headers={"Origin": origin})
        assert status == 403, origin
        assert data == {"ok": False, "error": "forbidden"}

    # Небезпечний Origin не має навіть запускати завдання.
    status, data, _ = client.json(
        "POST", "/api/convert", {"url": "https://example.com/song.wav"}, headers={"Origin": "https://evil.example"}
    )
    assert status == 403
    assert client.json("GET", "/api/status")[1]["job"] == {"state": "idle"}

    for origin in [client.origin(), f"http://localhost:{client.port}", None]:
        headers = {"Origin": origin} if origin else {}
        status, data, _ = client.json("POST", "/api/reset", {}, headers=headers)
        assert status == 200, origin
        assert data == {"ok": True}


def test_malformed_post_bodies_are_rejected(ctx) -> None:
    client = ctx["client"]
    status, data, _ = client.json("POST", "/api/convert", raw_body=b"{not json", headers={"Content-Type": "application/json"})
    assert status == 400 and data["ok"] is False
    status, data, _ = client.json("POST", "/api/convert", raw_body=b"[1,2,3]", headers={"Content-Type": "application/json"})
    assert status == 400
    status, data, _ = client.json("POST", "/api/convert", raw_body=b"", headers={"Content-Type": "application/json"})
    assert status == 200
    assert data["accepted"] is False and data["kind"] == "invalid"


def test_convert_validation_and_notices_via_api(ctx) -> None:
    client = ctx["client"]
    cases = [
        ({}, "invalid", None),
        ({"url": ""}, "invalid", None),
        ({"url": "not a link"}, "invalid", INVALID_MESSAGE),
        ({"url": "https://open.spotify.com/track/abc"}, "notice", "Spotify"),
        ({"url": "https://music.youtube.com/watch?v=abc"}, "notice", "YouTube Music"),
        ({"url": "https://soundcloud.com/artist/track"}, "notice", "SoundCloud не підключено"),
        ({"url": "https://soundcloud.com/discover/sets/charts-top:all-music"}, "notice", "Це не окремий трек"),
        ({"url": "https://example.com/" + "a" * 5000 + ".mp3"}, "invalid", None),
        ({"url": 12345}, "invalid", None),
    ]
    for payload, kind, fragment in cases:
        status, data, _ = client.json("POST", "/api/convert", payload)
        assert status == 200, payload
        assert data["accepted"] is False, payload
        assert data["kind"] == kind, payload
        blob = (data.get("message") or "") + (data.get("title") or "")
        if fragment:
            assert fragment in blob, payload
    assert client.json("GET", "/api/status")[1]["job"] == {"state": "idle"}


def test_local_file_conversion_through_api(ctx, media) -> None:
    client = ctx["client"]
    out_dir: Path = ctx["settings"].output_dir

    status, accepted, _ = client.json("POST", "/api/convert", {"url": f'"{media["pisnya"]}"'}, headers={"Origin": client.origin()})
    assert status == 200 and accepted == {"accepted": True}

    job = wait_job(client, lambda job: job.get("state") != "working")["job"]
    assert job["state"] == "done", job
    assert job["file_name"] == "Пісня.mp3"
    assert job["quality"] == "MP3 · 320 kbps"
    saved = out_dir / "Пісня.mp3"
    assert Path(job["path"]) == saved and saved.is_file()

    # Зрозуміла помилка під полем для відсутнього файлу — без запуску завдання.
    missing = str(out_dir / "зник.mp3")
    status, rejected, _ = client.json("POST", "/api/convert", {"url": missing})
    assert status == 200 and rejected["accepted"] is False and rejected["kind"] == "invalid"
    assert "не знайдено" in rejected["message"]
    assert client.json("GET", "/api/status")[1]["job"] == job, "невдала перевірка не змінює стан"


def test_direct_conversion_through_api(ctx, fixture_server, monkeypatch) -> None:
    client = ctx["client"]
    out_dir: Path = ctx["settings"].output_dir
    url = fixture_server.url("/files/My%20Track.wav")
    status, accepted, _ = client.json("POST", "/api/convert", {"url": url}, headers={"Origin": client.origin()})
    assert status == 200 and accepted == {"accepted": True}

    data = wait_job(client, lambda job: job.get("state") != "working")
    job = data["job"]
    assert job["state"] == "done", job
    saved = out_dir / "My Track.mp3"
    assert Path(job["path"]) == saved and saved.is_file()
    assert job["file_name"] == "My Track.mp3"
    assert job["title"] == "My Track"
    assert job["quality"] == "MP3 · 320 kbps"
    assert job["reencoded"] is True
    assert job["size_bytes"] == saved.stat().st_size
    assert job["folder"] == str(out_dir)
    assert job["folder_display"]

    # Статус після завершення стабільний.
    assert client.json("GET", "/api/status")[1]["job"] == job

    calls = []

    def fake_reveal(path, *, select=True):
        calls.append((Path(path), select))
        return True

    import sound2mp3.server as server_module

    monkeypatch.setattr(server_module, "reveal_in_file_manager", fake_reveal)
    status, data, _ = client.json("POST", "/api/open-folder", {})
    assert status == 200 and data == {"ok": True}
    assert calls == [(saved, True)]

    status, data, _ = client.json("POST", "/api/reset", {})
    assert data == {"ok": True}
    assert client.json("GET", "/api/status")[1]["job"] == {"state": "idle"}


def test_cancel_and_reset_via_api(ctx, fixture_server) -> None:
    client = ctx["client"]
    status, accepted, _ = client.json("POST", "/api/convert", {"url": fixture_server.url("/slow.wav")})
    assert status == 200 and accepted == {"accepted": True}
    wait_job(client, lambda job: job.get("state") == "working" and job.get("phase") == "downloading")

    status, data, _ = client.json("POST", "/api/reset", {})
    assert data == {"ok": False}, "не можна скидати під час роботи"

    status, data, _ = client.json("POST", "/api/cancel", {}, headers={"Origin": client.origin()})
    assert data == {"ok": True}
    status, data, _ = client.json("POST", "/api/cancel", {})
    assert data == {"ok": False}

    data = wait_job(client, lambda job: job.get("state") != "working")
    assert data["job"] == {"state": "idle", "cancelled": True}
    out_dir: Path = ctx["settings"].output_dir
    assert not out_dir.exists() or not any(out_dir.iterdir())
    assert client.json("POST", "/api/reset", {})[1] == {"ok": True}


def test_paste_helper_endpoint(ctx, monkeypatch) -> None:
    calls = []

    def fake_helper(*args, timeout=180.0):
        calls.append(args)
        return "https://example.com/pasted.wav"

    monkeypatch.setattr("sound2mp3.server.run_helper", fake_helper)
    status, data, _ = ctx["client"].json("POST", "/api/paste", {})
    assert status == 200 and data == {"text": "https://example.com/pasted.wav"}
    assert calls == [("paste",)]


def test_choose_folder_endpoint(ctx, tmp_path, monkeypatch) -> None:
    ctx["settings"].output_dir.mkdir(parents=True, exist_ok=True)
    new_folder = tmp_path / "Моя музика"
    new_folder.mkdir()
    result = {"value": str(new_folder), "calls": []}

    def fake_helper(*args, timeout=180.0):
        result["calls"].append(args)
        return result["value"]

    monkeypatch.setattr("sound2mp3.server.run_helper", fake_helper)
    client = ctx["client"]

    # Скасування діалогу.
    result["value"] = ""
    status, data, _ = client.json("POST", "/api/choose-folder", {})
    assert data == {"ok": False, "cancelled": True}
    assert ctx["settings"].output_dir != new_folder

    # Неіснуюча тека.
    result["value"] = str(tmp_path / "missing")
    status, data, _ = client.json("POST", "/api/choose-folder", {})
    assert data == {"ok": False, "message": "Цю теку не знайдено."}
    assert ctx["settings"].output_dir != new_folder

    # Успішний вибір.
    result["value"] = str(new_folder)
    status, data, _ = client.json("POST", "/api/choose-folder", {})
    assert status == 200
    assert data == {"ok": True, "folder": str(new_folder), "folder_display": display_folder(new_folder)}
    assert ctx["settings"].output_dir == new_folder
    saved = json.loads(ctx["settings"].settings_file.read_text(encoding="utf-8"))
    assert Path(saved["output_dir"]) == new_folder
    status_data = client.json("GET", "/api/status")[1]
    assert Path(status_data["folder"]) == new_folder
    assert status_data["folder_display"] == display_folder(new_folder)
    # Перший аргумент helper — початкова тека (стара).
    assert result["calls"][0][0] == "pick-folder"


def test_open_folder_without_done_job_opens_output_folder(ctx, monkeypatch) -> None:
    import sound2mp3.server as server_module

    calls = []

    def fake_reveal(path, *, select=True):
        calls.append((Path(path), select))
        return True

    monkeypatch.setattr(server_module, "reveal_in_file_manager", fake_reveal)
    out_dir: Path = ctx["settings"].output_dir
    assert not out_dir.exists()
    status, data, _ = ctx["client"].json("POST", "/api/open-folder", {})
    assert data == {"ok": True}
    assert out_dir.is_dir()
    assert calls == [(out_dir, False)]


def test_open_folder_failure_is_reported(ctx, monkeypatch) -> None:
    import sound2mp3.server as server_module

    monkeypatch.setattr(server_module, "reveal_in_file_manager", lambda path, *, select=True: False)
    status, data, _ = ctx["client"].json("POST", "/api/open-folder", {})
    assert status == 200 and data == {"ok": False}


def test_soundcloud_login_and_logout_endpoints(ctx) -> None:
    client = ctx["client"]
    status, data, _ = client.json("POST", "/api/soundcloud/login", {})
    assert status == 200
    assert data["ok"] is False
    assert "не налаштовано" in data["message"]
    status, data, _ = client.json("POST", "/api/soundcloud/logout", {})
    assert status == 200 and data == {"ok": True}
    assert client.json("GET", "/api/status")[1]["soundcloud"]["state"] == "not_configured"
