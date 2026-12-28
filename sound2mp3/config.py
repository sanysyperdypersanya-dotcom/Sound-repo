"""Налаштування застосунку: тека виводу, ключі SoundCloud, шляхи."""

from __future__ import annotations

import ctypes
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from . import APP_NAME

DEFAULT_REDIRECT_URI = "http://localhost:53117/oauth/callback"


def project_root() -> Path:
    """Тека, з якої запущено програму (або тека exe у зібраній версії)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """Тека для налаштувань і токенів (не в теці проєкту)."""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


def known_music_dir() -> Path | None:
    """Системна тека «Музика» (враховує OneDrive і локалізацію Windows)."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        # FOLDERID_Music {4BD8D571-6D19-48D3-BE97-422220080E43}
        guid = GUID(
            0x4BD8D571,
            0x6D19,
            0x48D3,
            (ctypes.c_ubyte * 8)(0xBE, 0x97, 0x42, 0x22, 0x20, 0x08, 0x0E, 0x43),
        )
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(GUID),
            wintypes.DWORD,
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None

        ptr = ctypes.c_void_p()
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr))
        if hr == 0 and ptr.value:
            try:
                return Path(ctypes.wstring_at(ptr.value))
            finally:
                ole32.CoTaskMemFree(ptr)
    except Exception:
        return None
    return None


def display_folder(path: Path) -> str:
    """Короткий шлях для інтерфейсу: «Музика\\Sound2MP3» замість повного."""
    try:
        resolved = Path(path).resolve()
    except OSError:
        return str(path)
    music = known_music_dir()
    if music is not None:
        try:
            rel = resolved.relative_to(music.resolve())
            return str(Path("Музика") / rel) if str(rel) != "." else "Музика"
        except ValueError:
            pass
    if os.name == "nt":
        try:
            rel = resolved.relative_to(Path.home().resolve())
            return "~\\" + str(rel)
        except ValueError:
            pass
    return str(path)


@dataclass
class Settings:
    output_dir: Path
    settings_file: Path | None = None
    soundcloud_client_id: str | None = None
    soundcloud_client_secret: str | None = None
    soundcloud_redirect_uri: str = DEFAULT_REDIRECT_URI

    def save_output_dir(self, new_dir: Path) -> None:
        self.output_dir = Path(new_dir)
        if self.settings_file is None:
            return
        try:
            self.settings_file.parent.mkdir(parents=True, exist_ok=True)
            data: dict[str, str] = {}
            if self.settings_file.is_file():
                try:
                    data = json.loads(self.settings_file.read_text(encoding="utf-8"))
                except ValueError:
                    data = {}
            data["output_dir"] = str(self.output_dir)
            self.settings_file.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            # Не вдалося зберегти вибір — тека все одно діє до перезапуску.
            pass


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_settings() -> Settings:
    root = project_root()
    ddir = data_dir()
    try:
        ddir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

    env: dict[str, str] = {}
    for candidate in (root / ".env", ddir / ".env"):
        if candidate.is_file():
            env.update(read_env_file(candidate))
    for key, value in os.environ.items():
        if key.startswith(("SOUND2MP3_", "SOUNDCLOUD_")):
            env[key] = value

    output_dir = (known_music_dir() or (Path.home() / "Music")) / APP_NAME
    if env.get("SOUND2MP3_OUTPUT_DIR"):
        output_dir = Path(env["SOUND2MP3_OUTPUT_DIR"]).expanduser()

    settings_file = ddir / "settings.json"
    if settings_file.is_file():
        try:
            saved = json.loads(settings_file.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("output_dir"):
                output_dir = Path(saved["output_dir"]).expanduser()
        except (OSError, ValueError):
            pass

    return Settings(
        output_dir=output_dir,
        settings_file=settings_file,
        soundcloud_client_id=env.get("SOUNDCLOUD_CLIENT_ID") or None,
        soundcloud_client_secret=env.get("SOUNDCLOUD_CLIENT_SECRET") or None,
        soundcloud_redirect_uri=env.get("SOUNDCLOUD_REDIRECT_URI") or DEFAULT_REDIRECT_URI,
    )
