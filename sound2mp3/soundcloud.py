"""SoundCloud: вхід через офіційний OAuth 2.1 (PKCE) і завантаження дозволених треків.

Працює лише з офіційним API SoundCloud і лише з треками, де автор увімкнув
завантаження. Потрібні власні ключі застосунку (SOUNDCLOUD_CLIENT_ID,
SOUNDCLOUD_CLIENT_SECRET) — SoundCloud видає їх зареєстрованим застосункам.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from .config import Settings, data_dir
from .download import USER_AGENT
from .errors import Notice, UserError

API_BASE = "https://api.soundcloud.com"
AUTH_URL = "https://secure.soundcloud.com/authorize"
TOKEN_URL = "https://secure.soundcloud.com/oauth/token"
OEMBED_URL = "https://soundcloud.com/oembed"
SHORT_LINK_HOST = "on.soundcloud.com"
LOGIN_TIMEOUT_SECONDS = 300
_MAX_SHORT_LINK_HOPS = 4
_PAGE_HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}


def is_soundcloud_short_link(url: str) -> bool:
    """Чи це коротке посилання on.soundcloud.com/<код>."""
    try:
        return (urlparse(url).hostname or "").lower() == SHORT_LINK_HOST
    except ValueError:
        return False


def _is_soundcloud_page_host(host: str | None) -> bool:
    host = (host or "").lower()
    return host in _PAGE_HOSTS or host.endswith(".soundcloud.com")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Забороняє opener'у самому йти за редіректом: адресу читаємо із Location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_SHORT_OPENER = urllib.request.build_opener(_NoRedirect)


class SoundCloudAuthRequired(Exception):
    """Немає дійсного токена користувача."""


class SoundCloudUnavailable(Exception):
    """Мережа або сам сервіс не відповідає."""


class _TokenError(Exception):
    """Токен-ендпоінт відхилив запит."""


def make_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _page(title: str, text: str) -> bytes:
    html = f"""<!doctype html>
<html lang="uk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — Sound2MP3</title>
<style>
  body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:#0F172A; color:#F8FAFC;
         font-family: "Segoe UI", system-ui, sans-serif; }}
  main {{ max-width:420px; padding:32px; text-align:center; }}
  h1 {{ font-size:22px; margin:0 0 10px; }}
  p {{ color:#CBD5E1; line-height:1.55; margin:0; }}
</style></head>
<body><main><h1>{title}</h1><p>{text}</p></main></body></html>"""
    return html.encode("utf-8")


class SoundCloud:
    def __init__(
        self,
        settings: Settings,
        *,
        token_path: Path | None = None,
        opener=None,
        browser_open=None,
    ) -> None:
        self.settings = settings
        self.token_path = token_path or (data_dir() / "soundcloud_token.json")
        self._open = opener or (lambda request, timeout=30: urllib.request.urlopen(request, timeout=timeout))
        # Для коротких посилань редірект читаємо вручну (лише заголовок Location, без тіла сторінки).
        self._short_open = opener or (lambda request, timeout=30: _SHORT_OPENER.open(request, timeout=timeout))
        self._open_browser = browser_open or (lambda url: webbrowser.open(url))
        self._lock = threading.RLock()
        self._login: dict | None = None
        self._token: dict | None = self._load_token()

    # ------------------------------------------------------------------ стан

    def configured(self) -> bool:
        return bool(self.settings.soundcloud_client_id and self.settings.soundcloud_client_secret)

    def connected(self) -> bool:
        return bool(self._token and self._token.get("access_token"))

    def status(self) -> dict:
        with self._lock:
            pending = self._login is not None
            connected = self.connected()
        configured = self.configured()
        if pending:
            state = "pending"
        elif connected:
            state = "connected"
        elif configured:
            state = "disconnected"
        else:
            state = "not_configured"
        return {"state": state, "configured": configured, "login_pending": pending}

    # ------------------------------------------------------------------ токени

    def _load_token(self) -> dict | None:
        try:
            data = json.loads(self.token_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not data.get("access_token"):
            return None
        return data

    def _store_token(self, data: dict) -> None:
        if not isinstance(data, dict) or not data.get("access_token"):
            raise _TokenError("token response has no access_token")
        token = {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token"),
            "expires_at": time.time() + float(data.get("expires_in") or 3600),
            "scope": data.get("scope", ""),
        }
        self._token = token
        try:
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            self.token_path.write_text(json.dumps(token, ensure_ascii=False), encoding="utf-8")
            try:
                os.chmod(self.token_path, 0o600)
            except OSError:
                pass
        except OSError:
            # Токен усе одно працює до кінця сесії.
            pass

    def _clear_token(self) -> None:
        self._token = None
        try:
            self.token_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _post_token(self, form: dict[str, str]) -> dict:
        body = urlencode(form).encode("utf-8")
        request = urllib.request.Request(
            TOKEN_URL,
            data=body,
            method="POST",
            headers={
                "Accept": "application/json; charset=utf-8",
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with self._open(request, timeout=30) as response:
                raw = response.read()
            data = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            details = ""
            try:
                details = exc.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            exc.close()
            raise _TokenError(f"HTTP {exc.code}: {details}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise SoundCloudUnavailable(str(exc)) from None
        if not isinstance(data, dict) or not data.get("access_token"):
            raise _TokenError("token response has no access_token")
        return data

    def _access_token(self) -> str:
        with self._lock:
            token = self._token
            if not token:
                raise SoundCloudAuthRequired()
            if float(token.get("expires_at", 0)) - 90 > time.time():
                return token["access_token"]
            refresh = token.get("refresh_token")
            if not refresh:
                self._clear_token()
                raise SoundCloudAuthRequired()
            form = {
                "grant_type": "refresh_token",
                "client_id": self.settings.soundcloud_client_id or "",
                "client_secret": self.settings.soundcloud_client_secret or "",
                "redirect_uri": self.settings.soundcloud_redirect_uri,
                "refresh_token": refresh,
            }
            try:
                data = self._post_token(form)
            except _TokenError:
                self._clear_token()
                raise SoundCloudAuthRequired() from None
            self._store_token(data)
            return self._token["access_token"]

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"OAuth {self._access_token()}"}

    # ------------------------------------------------------------------ вхід

    def begin_login(self) -> dict:
        """Починає вхід: піднімає локальний callback-сервер і відкриває браузер."""
        if not self.configured():
            return {
                "ok": False,
                "message": "SoundCloud не налаштовано: додайте ключі застосунку у файл .env (див. README).",
            }
        with self._lock:
            if self._login is not None:
                return {"ok": True}

            redirect_uri = self.settings.soundcloud_redirect_uri
            try:
                redirect = urlparse(redirect_uri)
                host = redirect.hostname
                port = redirect.port or 80
            except ValueError:
                return {"ok": False, "message": "Некоректний SOUNDCLOUD_REDIRECT_URI у файлі .env."}
            if redirect.scheme != "http" or host not in ("localhost", "127.0.0.1"):
                return {
                    "ok": False,
                    "message": "SOUNDCLOUD_REDIRECT_URI має бути локальною адресою виду http://localhost:53117/oauth/callback.",
                }
            callback_path = (redirect.path or "/").rstrip("/") or "/"

            verifier, challenge = make_pkce()
            state = secrets.token_urlsafe(24)
            session: dict = {
                "state": state,
                "verifier": verifier,
                "redirect_uri": redirect_uri,
                "event": threading.Event(),
                "result": None,
                "server": None,
            }
            session_ref = session

            class CallbackHandler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802
                    parsed = urlparse(self.path)
                    path = parsed.path.rstrip("/") or "/"
                    params = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
                    if path != callback_path or not ({"code", "error"} & params.keys()):
                        self._respond(404, _page("Сторінка не знайдена", "Це службова адреса Sound2MP3 для входу в SoundCloud."))
                        return
                    if session_ref["result"] is None:
                        session_ref["result"] = params
                        session_ref["event"].set()
                    if params.get("error"):
                        self._respond(400, _page("Вхід не вдався", "SoundCloud не підтвердив вхід. Поверніться у Sound2MP3 і спробуйте ще раз."))
                    elif params.get("state") != state:
                        self._respond(400, _page("Вхід не вдався", "Перевірка безпеки не пройшла. Поверніться у Sound2MP3 і спробуйте ще раз."))
                    else:
                        self._respond(200, _page("Вхід отримано", "Можна закрити цю вкладку й повернутися у Sound2MP3."))

                def _respond(self, code: int, body: bytes) -> None:
                    self.send_response(code)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, fmt: str, *args) -> None:  # тихо
                    return

            try:
                server = HTTPServer(("127.0.0.1", port), CallbackHandler)
            except OSError:
                return {
                    "ok": False,
                    "message": f"Не вдалося відкрити локальний порт {port} для входу. Закрийте програму, що його займає, або змініть SOUNDCLOUD_REDIRECT_URI.",
                }
            session["server"] = server
            self._login = session
            threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.2},
                daemon=True, name="soundcloud-oauth-http",
            ).start()
            threading.Thread(
                target=self._finish_login, args=(session,),
                daemon=True, name="soundcloud-oauth-flow",
            ).start()

            query = urlencode(
                {
                    "client_id": self.settings.soundcloud_client_id,
                    "redirect_uri": redirect_uri,
                    "response_type": "code",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "state": state,
                }
            )
            auth_url = f"{AUTH_URL}?{query}"

        try:
            self._open_browser(auth_url)
        except Exception:
            session["event"].set()
            with self._lock:
                if self._login is session:
                    self._login = None
            return {"ok": False, "message": "Не вдалося відкрити браузер для входу в SoundCloud."}
        return {"ok": True}

    def _finish_login(self, session: dict) -> None:
        server: HTTPServer = session["server"]
        try:
            session["event"].wait(timeout=LOGIN_TIMEOUT_SECONDS)
            result = session["result"] or {}
            if result.get("code") and result.get("state") == session["state"] and not result.get("error"):
                form = {
                    "grant_type": "authorization_code",
                    "client_id": self.settings.soundcloud_client_id or "",
                    "client_secret": self.settings.soundcloud_client_secret or "",
                    "redirect_uri": session["redirect_uri"],
                    "code": result["code"],
                    "code_verifier": session["verifier"],
                }
                data = self._post_token(form)
                with self._lock:
                    # Користувач міг вийти або вхід уже скасовано, поки йшов обмін коду.
                    if self._login is session and not (session["result"] or {}).get("error"):
                        self._store_token(data)
        except Exception:
            pass
        finally:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
            with self._lock:
                if self._login is session:
                    self._login = None

    def logout(self) -> None:
        with self._lock:
            session = self._login
            if session is not None:
                session["result"] = {"error": "cancelled"}
                session["event"].set()
                self._login = None
            token = (self._token or {}).get("access_token")
            self._clear_token()
        if token:
            self._revoke(token)

    def _revoke(self, token: str) -> None:
        """Повідомляє SoundCloud, що застосунок більше не діє від імені користувача."""
        request = urllib.request.Request(
            f"{API_BASE}/disconnect",
            data=b"",
            method="POST",
            headers={
                "Authorization": f"OAuth {token}",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with self._open(request, timeout=5) as response:
                try:
                    response.read()
                except Exception:
                    pass
        except Exception:
            # Вихід має працювати навіть без мережі: локальний токен уже видалено.
            pass

    # ------------------------------------------------------- публічні дані без ключів

    def expand_short_link(self, url: str) -> str | None:
        """Розгортає on.soundcloud.com/<код> у повну адресу SoundCloud.

        Потрібні лише редіректи (заголовок Location), без ключів і без завантаження
        сторінки. Іде не більше ніж 4 кроки й лише на сайти SoundCloud. Повертає
        кінцеву адресу або None, якщо це не коротке посилання чи розгорнути не вдалося.
        """
        if not is_soundcloud_short_link(url):
            return None
        current = url
        for _ in range(_MAX_SHORT_LINK_HOPS):
            request = urllib.request.Request(
                current, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*"}
            )
            try:
                with self._short_open(request, timeout=6) as response:
                    try:
                        response.read(1)
                    except Exception:
                        pass
                return None  # не редірект — адресу не отримали
            except urllib.error.HTTPError as exc:
                code = exc.code
                location = exc.headers.get("Location") if exc.headers is not None else None
                try:
                    exc.read()
                except Exception:
                    pass
                exc.close()
            except Exception:
                return None
            if code not in (301, 302, 303, 306, 307, 308) or not location:
                return None
            location = urljoin(current, location)
            parsed = urlparse(location)
            if parsed.scheme not in ("http", "https") or not _is_soundcloud_page_host(parsed.hostname):
                return None
            if (parsed.hostname or "").lower() != SHORT_LINK_HOST:
                return location
            current = location
        return None

    def _oembed_info(self, url: str) -> dict | None:
        """Назва й виконавець треку через публічний oEmbed SoundCloud (без ключів)."""
        endpoint = f"{OEMBED_URL}?{urlencode({'format': 'json', 'url': url})}"
        request = urllib.request.Request(
            endpoint, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        try:
            with self._open(request, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        title = str(data.get("title") or "").strip()
        author = str(data.get("author_name") or "").strip()
        # oEmbed SoundCloud віддає заголовок у форматі «Назва by Виконавець».
        if author and title.endswith(" by " + author):
            title = title[: -(len(author) + 4)].strip()
        title = title[:140]
        author = author[:80]
        if not title:
            title = author or "Трек SoundCloud"
        return {"title": title, "artist": author}

    def _downloadable_flag(self, url: str) -> bool | None:
        """Чи ввімкнув автор завантаження: читає публічний прапорець зі сторінки треку.

        True/False — якщо прапорець знайдено, None — якщо сторінку не вдалося прочитати
        або формат змінився (тоді просто не робимо жодних висновків).
        """
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"}
        )
        try:
            with self._open(request, timeout=6) as response:
                html = response.read(500_000).decode("utf-8", "replace")
        except Exception:
            return None
        match = re.search(r'"downloadable"\s*:\s*(true|false)', html)
        return match.group(1) == "true" if match else None

    def public_track_info(self, url: str) -> dict | None:
        """Публічна інформація про трек без ключів: назва, виконавець, чи дозволене завантаження."""
        info = self._oembed_info(url)
        if info is None:
            return None
        info["download_allowed"] = self._downloadable_flag(url)
        return info

    # ------------------------------------------------------------------ API

    def _resolve_http_error(self, code: int) -> None:
        if code == 401:
            self._clear_token()
            raise SoundCloudAuthRequired()
        if code == 404:
            raise Notice(
                "Трек не знайдено",
                "Перевірте посилання — можливо, трек видалено або він приватний.",
            )
        if code == 403:
            raise Notice(
                "Немає доступу",
                "SoundCloud не віддав цей трек. Можливо, він приватний або заблокований у вашому регіоні.",
            )
        if code == 429:
            raise Notice(
                "Забагато запитів",
                "SoundCloud тимчасово обмежив запити. Спробуйте за кілька хвилин.",
            )
        raise UserError(
            "SoundCloud тимчасово недоступний. Спробуйте ще раз.",
            title="Не вдалося отримати трек",
            details=f"HTTP {code}",
        )

    @staticmethod
    def _read_json_response(response):
        return json.loads(response.read().decode("utf-8"))

    def resolve(self, url: str) -> dict:
        token = self._access_token()
        endpoint = f"{API_BASE}/resolve?{urlencode({'url': url})}"
        headers = {
            "Authorization": f"OAuth {token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        location: str | None = None
        data = None
        try:
            with self._open(urllib.request.Request(endpoint, headers=headers), timeout=30) as response:
                data = self._read_json_response(response)
        except urllib.error.HTTPError as exc:
            code = exc.code
            if code in (301, 302, 303, 307, 308):
                # Документація SoundCloud описує /resolve як 302 із заголовком
                # Location і тілом {"status": ..., "location": ...}. urllib сам
                # іде за Location; якщо заголовка немає — беремо адресу з тіла.
                location = exc.headers.get("Location") if exc.headers is not None else None
                body = b""
                try:
                    body = exc.read()
                except Exception:
                    pass
                exc.close()
                if not location:
                    try:
                        payload = json.loads(body.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        payload = None
                    if isinstance(payload, dict) and isinstance(payload.get("location"), str):
                        location = payload["location"]
                if not location:
                    self._resolve_http_error(code)
            else:
                try:
                    exc.read()
                except Exception:
                    pass
                exc.close()
                self._resolve_http_error(code)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise SoundCloudUnavailable(str(exc)) from None

        if location:
            try:
                with self._open(urllib.request.Request(location, headers=headers), timeout=30) as response:
                    data = self._read_json_response(response)
            except urllib.error.HTTPError as exc:
                code = exc.code
                try:
                    exc.read()
                except Exception:
                    pass
                exc.close()
                self._resolve_http_error(code)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                raise SoundCloudUnavailable(str(exc)) from None

        if not isinstance(data, dict):
            raise Notice("Це не трек", "Посилання веде не на трек. Вставте посилання на окремий трек SoundCloud.")
        kind = data.get("kind")
        if kind in ("playlist", "system-playlist"):
            raise Notice("Це набір треків", "Це набір треків. Вставте посилання на окремий трек.")
        if kind != "track":
            raise Notice("Це не трек", "Посилання веде не на трек. Вставте посилання на окремий трек SoundCloud.")

        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        artist = str(data.get("metadata_artist") or user.get("username") or "").strip()
        title = str(data.get("title") or "").strip()
        display_title = f"{artist} — {title}" if artist and title else (title or artist or "Трек SoundCloud")
        download_url = data.get("download_url") if isinstance(data.get("download_url"), str) else ""
        downloadable = bool(data.get("downloadable")) and bool(download_url)
        return {
            "kind": "track",
            "id": data.get("id"),
            "title": title or "Трек",
            "artist": artist,
            "display_title": display_title,
            "downloadable": downloadable,
            "download_url": download_url,
            "duration": data.get("duration") or 0,
        }
