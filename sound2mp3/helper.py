"""Допоміжні дії в окремому процесі: буфер обміну й вибір теки (tkinter).

Окремий процес потрібен, щоб діалоги й tkinter не конфліктували з вікном
pywebview і працювали однаково у звичайному запуску та зібраному exe.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def helper_command(*args: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--helper", *args]
    return [sys.executable, "-m", "sound2mp3", "--helper", *args]


def run_helper(*args: str, timeout: float = 180.0) -> str:
    """Запускає helper і повертає текст із тимчасового файлу ('' у разі невдачі)."""
    fd, tmp_name = tempfile.mkstemp(prefix="s2m-helper-", suffix=".txt")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        command = helper_command(*args, str(tmp))
        try:
            subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        try:
            return tmp.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _clipboard_text() -> str:
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        try:
            return root.clipboard_get()
        except tk.TclError:
            return ""
        finally:
            root.destroy()
    except Exception:
        return ""


def _pick_folder(initial: str) -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        try:
            options: dict = {"parent": root, "title": "Куди зберігати MP3", "mustexist": True}
            if initial and Path(initial).is_dir():
                options["initialdir"] = initial
            chosen = filedialog.askdirectory(**options)
        finally:
            root.destroy()
        return chosen or ""
    except Exception:
        return ""


def helper_main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 2
    action, out_file = argv[0], Path(argv[-1])
    if action == "paste":
        text = _clipboard_text()
    elif action == "pick-folder":
        text = _pick_folder(argv[1] if len(argv) >= 3 else "")
    else:
        return 2
    try:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(text, encoding="utf-8")
    except OSError:
        return 1
    return 0
