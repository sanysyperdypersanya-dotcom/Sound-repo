from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import pytest

from sound2mp3 import soundcloud as sc_mod
from sound2mp3.config import DEFAULT_REDIRECT_URI, Settings
from sound2mp3.errors import Notice, UserError
from sound2mp3.soundcloud import (
    API_BASE,
    AUTH_URL,
    TOKEN_URL,
    SoundCloud,
    SoundCloudAuthRequired,
    SoundCloudUnavailable,
    make_pkce,
)


class FakeResponse:
    def __init__(self, body: bytes = b"{}", status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self, *_args) -> bytes:
        return self._body

    def close(self) -> None:
        return

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeHTTP:
    """Керований «сервер» SoundCloud: записує requests і віддає заздалегідь задані відповіді."""

    def __init__(self, responder=None) -> None:
        self.requests: list[urllib.request.Request] = []
        self._responder = responder or (lambda request: {"ok": True})

    def __call__(self, request, timeout=30):
        self.requests.append(request)
        result = self._responder(request)
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, FakeResponse):
            return result
        return FakeResponse(json.dumps(result).encode("utf-8"))

    @staticmethod
    def info(request: urllib.request.Request) -> dict:
        headers = {k.lower(): v for k, v in request.headers.items()}
        body = request.data.decode("utf-8") if request.data else ""
        return {
            "url": request.full_url,
            "method": request.get_method(),
            "headers": headers,
            "form": {k: v[0] for k, v in parse_qs(body).items()},
        }


def http_error(url: str, code: int, body: bytes = b""):
    return urllib.error.HTTPError(url, code, f"HTTP {code}", hdrs=None, fp=io.BytesIO(body))


def make_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        output_dir=tmp_path / "out",
        settings_file=tmp_path / "settings.json",
        soundcloud_client_id="client-id",
        soundcloud_client_secret="client-secret",
    )
    defaults.update(overrides)
    return Settings(**defaults)


def write_token(path: Path, **overrides) -> None:
    data = {
        "access_token": "token-1",
        "refresh_token": "refresh-1",
        "expires_at": time.time() + 3600,
        "scope": "",
    }
    data.update(overrides)
    path.write_text(json.dumps(data), encoding="utf-8")


def wait_until(predicate, timeout: float = 8.0, interval: float = 0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("Не дочекалися потрібного стану")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_get_no_proxy(url: str) -> tuple[int, str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        exc.close()
        return exc.code, body


# ------------------------------------------------------------------ PKCE


def test_make_pkce_matches_rfc7636() -> None:
    verifier, challenge = make_pkce()
    assert 43 <= len(verifier) <= 128
    assert all(ch.isalnum() or ch in "-._~" for ch in verifier)
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert challenge == expected
    assert "=" not in challenge
    other_verifier, other_challenge = make_pkce()
    assert other_verifier != verifier and other_challenge != challenge


# ------------------------------------------------------------------ статуси й токени


def test_status_states(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"

    no_creds = SoundCloud(Settings(output_dir=tmp_path / "out", settings_file=None), token_path=token_path)
    assert no_creds.status() == {"state": "not_configured", "configured": False, "login_pending": False}
    assert not no_creds.configured() and not no_creds.connected()

    sc = SoundCloud(make_settings(tmp_path), token_path=token_path)
    assert sc.status() == {"state": "disconnected", "configured": True, "login_pending": False}

    write_token(token_path)
    sc2 = SoundCloud(make_settings(tmp_path), token_path=token_path)
    assert sc2.status() == {"state": "connected", "configured": True, "login_pending": False}
    assert sc2.connected()


def test_broken_token_file_is_ignored(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    token_path.write_text("{not json", encoding="utf-8")
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path)
    assert sc.status()["state"] == "disconnected"

    token_path.write_text(json.dumps({"no_access_token": True}), encoding="utf-8")
    assert SoundCloud(make_settings(tmp_path), token_path=token_path).status()["state"] == "disconnected"


def test_valid_token_is_used_without_network(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    http = FakeHTTP(lambda request: pytest.fail("мережа не потрібна для дійсного токена"))
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=http)
    assert sc.auth_headers() == {"Authorization": "OAuth token-1"}
    assert http.requests == []


def test_expired_token_is_refreshed_and_rotated(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path, expires_at=time.time() - 5, refresh_token="refresh-one")
    http = FakeHTTP(lambda request: {"access_token": "token-2", "refresh_token": "refresh-two", "expires_in": 3600})
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=http)

    assert sc.auth_headers() == {"Authorization": "OAuth token-2"}
    assert len(http.requests) == 1
    info = FakeHTTP.info(http.requests[0])
    assert info["url"] == TOKEN_URL
    assert info["method"] == "POST"
    assert info["form"] == {
        "grant_type": "refresh_token",
        "client_id": "client-id",
        "client_secret": "client-secret",
        "redirect_uri": "http://localhost:53117/oauth/callback",
        "refresh_token": "refresh-one",
    }
    stored = json.loads(token_path.read_text(encoding="utf-8"))
    assert stored["access_token"] == "token-2"
    assert stored["refresh_token"] == "refresh-two"
    assert stored["expires_at"] > time.time() + 3000

    # Другий виклик має взяти вже оновлений токен без мережі.
    assert sc.auth_headers() == {"Authorization": "OAuth token-2"}
    assert len(http.requests) == 1


def test_expired_token_without_refresh_clears_session(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path, expires_at=time.time() - 5, refresh_token=None)
    http = FakeHTTP(lambda request: pytest.fail("не має бути запиту"))
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=http)
    with pytest.raises(SoundCloudAuthRequired):
        sc.auth_headers()
    assert sc.status()["state"] == "disconnected"
    assert not token_path.exists()


def test_rejected_refresh_clears_token_and_requires_auth(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path, expires_at=time.time() - 5)
    http = FakeHTTP(lambda request: http_error(TOKEN_URL, 400, b'{"error":"invalid_grant"}'))
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=http)
    with pytest.raises(SoundCloudAuthRequired):
        sc.auth_headers()
    assert sc.status()["state"] == "disconnected"
    assert not token_path.exists()


def test_refresh_network_error_is_unavailable(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path, expires_at=time.time() - 5)
    http = FakeHTTP(lambda request: urllib.error.URLError("no network"))
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=http)
    with pytest.raises(SoundCloudUnavailable):
        sc.auth_headers()
    # Токен не втрачаємо через тимчасову мережеву помилку.
    assert token_path.exists()


# ------------------------------------------------------------------ resolve


TRACK_URL = "https://soundcloud.com/artist/song"


def _track_payload(**overrides) -> dict:
    data = {
        "kind": "track",
        "id": 42,
        "title": "Song Title",
        "user": {"username": "User Name"},
        "metadata_artist": "Meta Artist",
        "downloadable": True,
        "download_url": f"{API_BASE}/tracks/42/download",
        "duration": 123456,
    }
    data.update(overrides)
    return data


def test_resolve_downloadable_track(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    http = FakeHTTP(lambda request: _track_payload())
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=http)
    track = sc.resolve(TRACK_URL)

    info = FakeHTTP.info(http.requests[0])
    assert info["url"].startswith(f"{API_BASE}/resolve?")
    assert parse_qs(urlparse(info["url"]).query)["url"] == [TRACK_URL]
    assert info["method"] == "GET"
    assert info["headers"]["authorization"] == "OAuth token-1"
    assert info["headers"]["accept"] == "application/json"

    assert track == {
        "kind": "track",
        "id": 42,
        "title": "Song Title",
        "artist": "Meta Artist",
        "display_title": "Meta Artist — Song Title",
        "downloadable": True,
        "download_url": f"{API_BASE}/tracks/42/download",
        "duration": 123456,
    }


def test_resolve_artist_falls_back_to_username_and_handles_missing_download(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    payload = _track_payload(metadata_artist="", downloadable=False, download_url=None)
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=FakeHTTP(lambda request: payload))
    track = sc.resolve(TRACK_URL)
    assert track["artist"] == "User Name"
    assert track["display_title"] == "User Name — Song Title"
    assert track["downloadable"] is False
    assert track["download_url"] == ""


def test_resolve_downloadable_true_without_url_is_not_downloadable(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    payload = _track_payload(download_url=None)
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=FakeHTTP(lambda request: payload))
    assert sc.resolve(TRACK_URL)["downloadable"] is False


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"kind": "playlist"}, "Це набір треків. Вставте посилання на окремий трек."),
        ({"kind": "system-playlist"}, "Це набір треків. Вставте посилання на окремий трек."),
        ({"kind": "user"}, "Посилання веде не на трек."),
        (["not", "a", "dict"], "Посилання веде не на трек."),
    ],
)
def test_resolve_non_track_raises_notice(tmp_path: Path, payload, fragment: str) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=FakeHTTP(lambda request: payload))
    with pytest.raises(Notice) as excinfo:
        sc.resolve(TRACK_URL)
    assert fragment in excinfo.value.message


@pytest.mark.parametrize(
    ("code", "fragment"),
    [
        (404, "не знайдено"),
        (403, "Немає доступу"),
        (429, "Забагато запитів"),
    ],
)
def test_resolve_notices_for_http_errors(tmp_path: Path, code: int, fragment: str) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    sc = SoundCloud(
        make_settings(tmp_path), token_path=token_path,
        opener=FakeHTTP(lambda request: http_error(f"{API_BASE}/resolve", code)),
    )
    with pytest.raises(Notice) as excinfo:
        sc.resolve(TRACK_URL)
    assert fragment in (excinfo.value.title + " " + excinfo.value.message)
    assert token_path.exists()


def test_resolve_401_clears_token_and_asks_to_login(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    sc = SoundCloud(
        make_settings(tmp_path), token_path=token_path,
        opener=FakeHTTP(lambda request: http_error(f"{API_BASE}/resolve", 401)),
    )
    with pytest.raises(SoundCloudAuthRequired):
        sc.resolve(TRACK_URL)
    assert not token_path.exists()
    assert sc.status()["state"] == "disconnected"


def test_resolve_500_is_user_error(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    sc = SoundCloud(
        make_settings(tmp_path), token_path=token_path,
        opener=FakeHTTP(lambda request: http_error(f"{API_BASE}/resolve", 500)),
    )
    with pytest.raises(UserError) as excinfo:
        sc.resolve(TRACK_URL)
    assert excinfo.value.title == "Не вдалося отримати трек"
    assert "SoundCloud тимчасово недоступний" in excinfo.value.message
    assert excinfo.value.details == "HTTP 500"


def test_resolve_network_error_is_unavailable(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    sc = SoundCloud(
        make_settings(tmp_path), token_path=token_path,
        opener=FakeHTTP(lambda request: urllib.error.URLError("offline")),
    )
    with pytest.raises(SoundCloudUnavailable):
        sc.resolve(TRACK_URL)


def test_resolve_follows_location_from_302_body(tmp_path: Path) -> None:
    """Якщо /resolve відповів 302 з location у JSON-тілі, запитуємо цю адресу з тим самим токеном."""
    token_path = tmp_path / "token.json"
    write_token(token_path)
    resource_url = f"{API_BASE}/tracks/42"

    def responder(request):
        if request.full_url.startswith(f"{API_BASE}/resolve?"):
            return http_error(
                request.full_url, 302,
                json.dumps({"status": "302 - Found", "location": resource_url}).encode("utf-8"),
            )
        return _track_payload()

    http = FakeHTTP(responder)
    sc = SoundCloud(make_settings(tmp_path), token_path=token_path, opener=http)
    track = sc.resolve(TRACK_URL)
    assert track["id"] == 42
    assert len(http.requests) == 2
    followed = FakeHTTP.info(http.requests[1])
    assert followed["url"] == resource_url
    assert followed["method"] == "GET"
    assert followed["headers"]["authorization"] == "OAuth token-1"


def test_resolve_redirect_without_location_is_user_error(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    sc = SoundCloud(
        make_settings(tmp_path), token_path=token_path,
        opener=FakeHTTP(lambda request: http_error(f"{API_BASE}/resolve", 302, b"{}")),
    )
    with pytest.raises(UserError) as excinfo:
        sc.resolve(TRACK_URL)
    assert excinfo.value.details == "HTTP 302"


# ------------------------------------------------------------------ OAuth-вхід


def test_begin_login_requires_credentials(tmp_path: Path) -> None:
    sc = SoundCloud(Settings(output_dir=tmp_path / "out", settings_file=None), token_path=tmp_path / "token.json")
    called: list[str] = []
    sc._open_browser = called.append  # type: ignore[method-assign]
    result = sc.begin_login()
    assert result["ok"] is False
    assert "не налаштовано" in result["message"]
    assert called == []
    assert sc.status()["login_pending"] is False


def test_begin_login_rejects_non_local_redirect_uri(tmp_path: Path) -> None:
    sc = SoundCloud(
        make_settings(tmp_path, soundcloud_redirect_uri="https://evil.example/callback"),
        token_path=tmp_path / "token.json",
    )
    called: list[str] = []
    sc._open_browser = called.append  # type: ignore[method-assign]
    result = sc.begin_login()
    assert result["ok"] is False
    assert "SOUNDCLOUD_REDIRECT_URI" in result["message"]
    assert called == []


def test_begin_login_reports_busy_port(tmp_path: Path, monkeypatch) -> None:
    class BusyServer:
        def __init__(self, *args, **kwargs):
            raise OSError("address already in use")

    monkeypatch.setattr(sc_mod, "HTTPServer", BusyServer)
    sc = SoundCloud(make_settings(tmp_path), token_path=tmp_path / "token.json")
    called: list[str] = []
    sc._open_browser = called.append  # type: ignore[method-assign]
    result = sc.begin_login()
    assert result["ok"] is False
    assert "локальний порт" in result["message"]
    assert called == []
    assert sc.status()["login_pending"] is False


def test_begin_login_browser_failure_cleans_pending(tmp_path: Path) -> None:
    port = free_port()
    redirect = f"http://127.0.0.1:{port}/oauth/callback"
    sc = SoundCloud(
        make_settings(tmp_path, soundcloud_redirect_uri=redirect),
        token_path=tmp_path / "token.json",
        opener=FakeHTTP(lambda request: pytest.fail("не має бути обміну токена")),
        browser_open=lambda url: (_ for _ in ()).throw(RuntimeError("no browser")),
    )
    result = sc.begin_login()
    assert result["ok"] is False
    assert "відкрити браузер" in result["message"]
    wait_until(lambda: sc.status()["login_pending"] is False)
    assert sc.status()["state"] == "disconnected"


def _login_harness(tmp_path: Path, callback_query: str):
    """Налаштовує вхід: фейковий браузер сам звертається до callback-сервера."""
    port = free_port()
    redirect = f"http://127.0.0.1:{port}/oauth/callback"
    token_path = tmp_path / "token.json"
    settings = make_settings(tmp_path, soundcloud_redirect_uri=redirect)
    http = FakeHTTP(
        lambda request: {
            "access_token": "fresh-token",
            "refresh_token": "fresh-refresh",
            "expires_in": 3600,
        }
    )
    state: dict = {"auth_url": None, "browser_calls": 0, "pages": [], "callback_builder": callback_query}

    def browser(auth_url: str) -> None:
        state["browser_calls"] += 1
        state["auth_url"] = auth_url
        query = {k: v[0] for k, v in parse_qs(urlparse(auth_url).query).items()}
        state["auth_query"] = query
        if state["callback_builder"] == "__valid__":
            cb = f"{redirect}?code=the-code&state={quote(query['state'])}"
        elif state["callback_builder"] == "__bad_state__":
            cb = f"{redirect}?code=the-code&state=wrong-state"
        else:
            cb = f"{redirect}?{state['callback_builder']}&state={quote(query['state'])}"
        state["pages"].append(http_get_no_proxy(cb))

    sc = SoundCloud(settings, token_path=token_path, opener=http, browser_open=browser)
    return sc, http, state, token_path, redirect


def test_login_pkce_flow_connects_and_stores_token(tmp_path: Path) -> None:
    sc, http, state, token_path, redirect = _login_harness(tmp_path, "__valid__")
    assert sc.status()["state"] == "disconnected"

    result = sc.begin_login()
    assert result == {"ok": True}
    wait_until(lambda: sc.status()["state"] == "connected")
    assert sc.status() == {"state": "connected", "configured": True, "login_pending": False}
    assert state["browser_calls"] == 1
    assert state["pages"][0][0] == 200
    assert "Вхід отримано" in state["pages"][0][1]

    auth = urlparse(state["auth_url"])
    assert f"{auth.scheme}://{auth.netloc}{auth.path}" == AUTH_URL
    query = state["auth_query"]
    assert query["client_id"] == "client-id"
    assert query["redirect_uri"] == redirect
    assert query["response_type"] == "code"
    assert query["code_challenge_method"] == "S256"
    assert query["state"]

    assert len(http.requests) == 1
    info = FakeHTTP.info(http.requests[0])
    assert info["url"] == TOKEN_URL
    assert info["method"] == "POST"
    assert info["form"]["grant_type"] == "authorization_code"
    assert info["form"]["code"] == "the-code"
    assert info["form"]["redirect_uri"] == redirect
    assert info["form"]["client_id"] == "client-id"
    assert info["form"]["client_secret"] == "client-secret"
    verifier = info["form"]["code_verifier"]
    expected_challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert expected_challenge == query["code_challenge"]

    stored = json.loads(token_path.read_text(encoding="utf-8"))
    assert stored["access_token"] == "fresh-token"
    assert stored["refresh_token"] == "fresh-refresh"
    assert sc.auth_headers() == {"Authorization": "OAuth fresh-token"}

    sc.logout()
    assert sc.status()["state"] == "disconnected"
    assert not token_path.exists()
    # Вихід також відкликає доступ застосунку на боці SoundCloud (POST /disconnect).
    assert len(http.requests) == 2
    revoke = FakeHTTP.info(http.requests[1])
    assert revoke["url"] == f"{API_BASE}/disconnect"
    assert revoke["method"] == "POST"
    assert revoke["headers"]["authorization"] == "OAuth fresh-token"


def test_logout_clears_local_token_even_if_revoke_fails(tmp_path: Path) -> None:
    token_path = tmp_path / "token.json"
    write_token(token_path)
    sc = SoundCloud(
        make_settings(tmp_path), token_path=token_path,
        opener=FakeHTTP(lambda request: urllib.error.URLError("offline")),
    )
    sc.logout()
    assert sc.status()["state"] == "disconnected"
    assert not token_path.exists()


@pytest.mark.parametrize(
    ("callback", "fragment"),
    [
        ("__bad_state__", "Перевірка безпеки не пройшла"),
        ("error=access_denied", "не підтвердив вхід"),
    ],
)
def test_login_rejects_bad_callback(tmp_path: Path, callback: str, fragment: str) -> None:
    sc, http, state, token_path, _redirect = _login_harness(tmp_path, callback)
    result = sc.begin_login()
    assert result == {"ok": True}
    wait_until(lambda: sc.status()["login_pending"] is False)
    assert sc.status()["state"] == "disconnected"
    assert not token_path.exists()
    assert http.requests == []
    assert state["pages"][0][0] == 400
    assert fragment in state["pages"][0][1]


def test_login_second_click_while_pending_does_not_reopen_browser(tmp_path: Path) -> None:
    sc, http, state, token_path, _redirect = _login_harness(tmp_path, "__valid__")
    # Браузер «відкрито», але callback ще не стався.
    sc._open_browser = lambda url: state.__setitem__("auth_url", url)  # type: ignore[method-assign]
    assert sc.begin_login() == {"ok": True}
    assert sc.status()["state"] == "pending"
    assert sc.begin_login() == {"ok": True}
    assert sc.status()["state"] == "pending"

    sc.logout()
    wait_until(lambda: sc.status()["login_pending"] is False)
    assert sc.status()["state"] == "disconnected"
    assert http.requests == []
    assert not token_path.exists()


def test_unknown_callback_path_returns_404_and_keeps_waiting(tmp_path: Path) -> None:
    port = free_port()
    redirect = f"http://127.0.0.1:{port}/oauth/callback"
    settings = make_settings(tmp_path, soundcloud_redirect_uri=redirect)
    pages: list[tuple[int, str]] = []

    def browser(auth_url: str) -> None:
        pages.append(http_get_no_proxy(f"http://127.0.0.1:{port}/favicon.ico"))
        pages.append(http_get_no_proxy(f"{redirect.replace('/oauth/callback', '/other')}?code=x&state=y"))

    sc = SoundCloud(
        settings, token_path=tmp_path / "token.json",
        opener=FakeHTTP(lambda request: pytest.fail("не має бути обміну")), browser_open=browser,
    )
    assert sc.begin_login() == {"ok": True}
    # Після сторонніх запитів вхід усе ще очікує завершення.
    assert sc.status()["state"] == "pending"
    assert [code for code, _ in pages] == [404, 404]
    sc.logout()
    wait_until(lambda: sc.status()["login_pending"] is False)


def test_oauth_constants_match_official_endpoints() -> None:
    assert AUTH_URL == "https://secure.soundcloud.com/authorize"
    assert TOKEN_URL == "https://secure.soundcloud.com/oauth/token"
    assert API_BASE == "https://api.soundcloud.com"
    assert DEFAULT_REDIRECT_URI == "http://localhost:53117/oauth/callback"
    assert sc_mod.LOGIN_TIMEOUT_SECONDS == 300
