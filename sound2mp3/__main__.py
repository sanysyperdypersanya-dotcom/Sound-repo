"""Точка входу: python -m sound2mp3 [--browser]."""

from __future__ import annotations

import os
import sys

USAGE = (
    "Sound2MP3 — посилання → MP3\n"
    "\n"
    "Використання: python -m sound2mp3 [--browser]\n"
    "  --browser   відкрити інтерфейс у браузері замість окремого вікна\n"
    "  --version   показати версію\n"
)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    # Зібраний exe без консолі не має stdout/stderr: підміняємо на «чорну діру»,
    # щоб службові print() у запасних гілках не валили запуск.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    # Службовий режим для буфера обміну й вибору теки (не імпортує нічого зайвого).
    if args and args[0] == "--helper":
        from .helper import helper_main

        return helper_main(args[1:])

    if "--version" in args:
        from . import __version__

        print(f"Sound2MP3 {__version__}")
        return 0
    if "--help" in args or "-h" in args:
        print(USAGE)
        return 0

    from .desktop import run_app

    return run_app(browser="--browser" in args)


if __name__ == "__main__":
    raise SystemExit(main())
